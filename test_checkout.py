import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import app

class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = app.DB
        app.DB = Path(self.temp.name) / 'orders.sqlite3'
        app.init()
        self.environment = patch.dict(os.environ, {
            'STRIPE_PAYMENT_LINK_URL': 'https://buy.stripe.com/test_example',
            'STRIPE_PAYMENT_LINK_ID': 'plink_test',
            'STRIPE_WEBHOOK_SECRET': 'whsec_test_local_only',
            'STRIPE_MODE': 'test',
        }, clear=True)
        self.environment.start()
        self.client = app.app.test_client()
        self.form = {'child': 'Sample Child', 'recipient': 'Test Purchaser', 'email': 'test@example.com'}

    def tearDown(self):
        self.environment.stop()
        app.DB = self.old_db
        self.temp.cleanup()

    def order(self):
        response = self.client.post('/order', data=self.form)
        self.assertEqual(response.status_code, 303)
        query = parse_qs(urlsplit(response.location).query)
        self.assertEqual(query['prefilled_email'], ['test@example.com'])
        with app.db() as connection:
            row = connection.execute('SELECT * FROM orders WHERE id=?',
                                     (query['client_reference_id'][0],)).fetchone()
        return row

    def notify(self, order, event_type='checkout.session.completed', **changes):
        session = {'id': 'cs_test_signed', 'client_reference_id': order['id'],
                   'payment_link': 'plink_test', 'livemode': False,
                   'payment_status': 'paid', 'amount_total': 699,
                   'currency': 'usd', 'mode': 'payment'}
        session.update(changes)
        body = json.dumps({'id': 'evt_local_test', 'object': 'event',
                           'type': event_type, 'data': {'object': session}}).encode()
        timestamp = str(int(time.time()))
        digest = hmac.new(b'whsec_test_local_only', timestamp.encode() + b'.' + body,
                          hashlib.sha256).hexdigest()
        return self.client.post('/stripe-webhook', data=body, content_type='application/json',
                                headers={'Stripe-Signature': f't={timestamp},v1={digest}'})

    def test_checkout_does_not_need_api_key(self):
        order = self.order()
        self.assertEqual(self.client.get('/download/' + order['token']).status_code, 403)
        self.assertIn(b'Test mode:', self.client.get('/').data)

    def test_preview_pdf(self):
        response = self.client.post('/order', data={**self.form, 'sample': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.client.get(response.location).data.startswith(b'%PDF'))

    def test_signed_payment_unlocks_pdf_and_is_idempotent(self):
        order = self.order()
        for _ in range(2):
            self.assertEqual(self.notify(order).status_code, 200)
        response = self.client.get('/download/' + order['token'])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b'%PDF'))
        self.assertIn(b'Download my Santa letter',
                      self.client.get('/success?session_id=cs_test_signed').data)

    def test_unpaid_and_delayed_payments(self):
        order = self.order()
        self.notify(order, payment_status='unpaid')
        self.assertEqual(self.client.get('/download/' + order['token']).status_code, 403)
        self.notify(order, event_type='checkout.session.async_payment_succeeded')
        self.assertEqual(self.client.get('/download/' + order['token']).status_code, 200)
        self.notify(order, event_type='checkout.session.async_payment_failed', payment_status='unpaid')
        self.assertEqual(self.client.get('/download/' + order['token']).status_code, 200)

    def test_wrong_link_amount_currency_or_environment_cannot_unlock(self):
        for changes in ({'payment_link': 'plink_other'}, {'amount_total': 1},
                        {'currency': 'eur'}, {'livemode': True}, {'mode': 'subscription'}):
            with self.subTest(changes=changes):
                order = self.order()
                self.notify(order, **changes)
                self.assertEqual(self.client.get('/download/' + order['token']).status_code, 403)

    def test_unsigned_or_forged_notifications_rejected(self):
        self.assertEqual(self.client.post('/stripe-webhook', data=b'{}').status_code, 400)
        self.assertEqual(self.client.post('/stripe-webhook', data=b'{}',
                         headers={'Stripe-Signature': 't=1,v1=bad'}).status_code, 400)

    def test_success_waits_for_notification_without_granting_access(self):
        response = self.client.get('/success?session_id=cs_test_pending')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'http-equiv="refresh"', response.data)
        self.assertNotIn(b'Download my Santa letter', response.data)
        response = self.client.get('/success?session_id=cs_test_pending&retry=20')
        self.assertNotIn(b'http-equiv="refresh"', response.data)

    def test_conflicting_session_cannot_replace_paid_purchase(self):
        order = self.order()
        self.notify(order)
        self.notify(order, id='cs_test_other')
        self.assertNotIn(b'Download my Santa letter',
                         self.client.get('/success?session_id=cs_test_other').data)

    def test_invalid_checkout_configuration_fails_closed(self):
        with patch.dict(os.environ, {'STRIPE_PAYMENT_LINK_URL': 'https://example.com/checkout'}):
            self.assertEqual(self.client.post('/order', data=self.form).status_code, 503)

if __name__ == '__main__':
    unittest.main()
