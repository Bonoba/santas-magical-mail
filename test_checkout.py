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
from io import BytesIO
from pypdf import PdfReader

class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_db = app.DB
        app.DB = Path(self.temp.name) / 'orders.sqlite3'
        app.init()
        self.environment = patch.dict(os.environ, {
            'PATH': os.environ.get('PATH', ''),
            'STRIPE_PAYMENT_LINK_URL': 'https://buy.stripe.com/test_example',
            'STRIPE_PAYMENT_LINK_ID': 'plink_test',
            'STRIPE_PAYMENT_LINK_DELUXE_URL': 'https://buy.stripe.com/test_deluxe',
            'STRIPE_PAYMENT_LINK_DELUXE_ID': 'plink_deluxe',
            'STRIPE_PAYMENT_LINK_FAMILY_URL': 'https://buy.stripe.com/test_family',
            'STRIPE_PAYMENT_LINK_FAMILY_ID': 'plink_family',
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

    def order(self, **fields):
        response = self.client.post('/order', data={**self.form, **fields})
        self.assertEqual(response.status_code, 303)
        query = parse_qs(urlsplit(response.location).query)
        self.assertEqual(query['prefilled_email'], ['test@example.com'])
        with app.db() as connection:
            row = connection.execute('SELECT * FROM orders WHERE id=?',
                                     (query['client_reference_id'][0],)).fetchone()
        return row

    def notify(self, order, event_type='checkout.session.completed', **changes):
        session = {'id': 'cs_test_signed', 'client_reference_id': order['id'],
                   'payment_link': os.environ[app.PACKAGES[order['package']]['id_env']], 'livemode': False,
                   'payment_status': 'paid', 'amount_total': app.PACKAGES[order['package']]['price_cents'],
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
        self.assertTrue(self.client.get(response.location+'/pdf').data.startswith(b'%PDF'))

    def test_signed_payment_unlocks_pdf_and_is_idempotent(self):
        order = self.order()
        for _ in range(2):
            self.assertEqual(self.notify(order).status_code, 200)
        response = self.client.get('/download/' + order['token'])
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.startswith(b'%PDF'))
        self.assertIn(b'Download my Santa package',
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
        self.assertNotIn(b'Download my Santa package', response.data)
        response = self.client.get('/success?session_id=cs_test_pending&retry=20')
        self.assertNotIn(b'http-equiv="refresh"', response.data)

    def test_conflicting_session_cannot_replace_paid_purchase(self):
        order = self.order()
        self.notify(order)
        self.notify(order, id='cs_test_other')
        self.assertNotIn(b'Download my Santa package',
                         self.client.get('/success?session_id=cs_test_other').data)

    def test_live_checkout_requires_durable_order_storage(self):
        with patch.dict(os.environ, {'STRIPE_MODE': 'live', 'DATABASE_URL': ''}):
            self.assertFalse(app.payments_ready())

    def test_invalid_checkout_configuration_fails_closed(self):
        with patch.dict(os.environ, {'STRIPE_PAYMENT_LINK_URL': 'https://example.com/checkout'}):
            self.assertEqual(self.client.post('/order', data=self.form).status_code, 503)


    def test_all_package_previews_and_personalization(self):
        for package, count in [('basic',1),('deluxe',2),('family',3)]:
            with self.subTest(package=package):
                form={**self.form,'package':package,'sample':'yes','child':'Avery',
                      'accomplishment':'helping a new classmate','wish':'a telescope',
                      'activity':'painting forest animals','message':'Keep sharing your wonderful ideas',
                      'child2':'Jordan','wish2':'a bicycle','child3':'Morgan','wish3':'a puzzle'}
                response=self.client.post('/order',data=form)
                pdf=PdfReader(BytesIO(self.client.get(response.location+'/pdf').data))
                self.assertEqual(len(pdf.pages),count)
                for page in pdf.pages:
                    self.assertIn('SAMPLE',page.extract_text())
                self.assertIn('Avery',pdf.pages[0].extract_text())
                if package=='deluxe':
                    self.assertIn('painting forest animals',pdf.pages[0].extract_text())
                    self.assertIn('Keep sharing your wonderful ideas',' '.join(pdf.pages[0].extract_text().split()))
                    self.assertIn('NICE LIST',pdf.pages[1].extract_text())
                    self.assertIn('Avery',pdf.pages[1].extract_text())
                if package=='family':
                    self.assertIn('Jordan',pdf.pages[1].extract_text())
                    self.assertNotIn('Morgan',pdf.pages[1].extract_text())
                    self.assertIn('Morgan',pdf.pages[2].extract_text())

    def test_family_allows_one_or_two_children(self):
        for fields,count in [({},1),({'child2':'Second Child'},2)]:
            order=self.order(package='family',**fields)
            self.assertEqual(len(PdfReader(app.pdf_for(order)).pages),count)

    def test_package_checkout_routes_and_price_tampering(self):
        for package in app.PACKAGES:
            response=self.client.post('/order',data={**self.form,'package':package,'amount':'1'})
            self.assertEqual(response.status_code,303)
            self.assertTrue(response.location.startswith(os.environ[app.PACKAGES[package]['url_env']]+'?'))
            oid=parse_qs(urlsplit(response.location).query)['client_reference_id'][0]
            with app.db() as connection:
                order=connection.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
            self.assertEqual(order['package'],package)

    def test_basic_payment_cannot_unlock_deluxe_or_family(self):
        for package in ('deluxe','family'):
            order=self.order(package=package)
            self.notify(order,payment_link='plink_test',amount_total=699)
            self.assertEqual(self.client.get('/download/'+order['token']).status_code,403)
            self.notify(order)
            response=self.client.get('/download/'+order['token'])
            self.assertEqual(response.status_code,200)
            self.assertIn(app.PACKAGES[package]['filename'],response.headers['Content-Disposition'])
            for page in PdfReader(BytesIO(response.data)).pages:
                self.assertNotIn('SAMPLE',page.extract_text())

    def test_unknown_package_rejected(self):
        self.assertEqual(self.client.post('/order',data={**self.form,'package':'free-deluxe'}).status_code,400)

    def test_optional_extra_fields_ignored_for_basic(self):
        order=self.order(activity='Ignore activity',message='Ignore message',child2='Ignore child')
        text=PdfReader(app.pdf_for(order)).pages[0].extract_text()
        self.assertNotIn('Ignore',text)

    def test_old_database_migration_preserves_orders(self):
        import sqlite3
        legacy=Path(self.temp.name)/'legacy.sqlite3'
        with sqlite3.connect(legacy) as connection:
            connection.execute('CREATE TABLE orders (id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, child TEXT NOT NULL, age TEXT, accomplishment TEXT, wish TEXT, recipient TEXT NOT NULL, email TEXT NOT NULL, postal_address TEXT, paid INTEGER NOT NULL DEFAULT 0, created TEXT NOT NULL, session_id TEXT)')
            connection.execute("INSERT INTO orders(id,token,child,recipient,email,created) VALUES('legacy','old-token','Legacy Child','Adult','test@example.com','2026')")
        app.DB=legacy
        app.init()
        app.init()
        order=app.find_order('old-token')
        self.assertEqual(order['package'],'basic')
        self.assertIn('Legacy Child',PdfReader(app.pdf_for(order)).pages[0].extract_text())

    def test_maximum_length_deluxe_inputs_fit_pages(self):
        order=self.order(package='deluxe',child='Alexandria '*5,accomplishment='Kind and thoughtful '*9,
                         wish='A wonderful new toy '*6,activity='Drawing beautiful pictures '*3,
                         message='Keep believing in yourself and showing kindness to everyone. '*3)
        pdf=PdfReader(app.pdf_for(order))
        self.assertEqual(len(pdf.pages),2)
        self.assertIn('Santa Claus',pdf.pages[0].extract_text())



    def test_preview_without_contact_details_or_names(self):
        for package,count in [('basic',1),('deluxe',2),('family',3)]:
            with self.subTest(package=package):
                response=self.client.post('/order',data={'package':package,'sample':'yes'})
                self.assertEqual(response.status_code,302)
                page=self.client.get(response.location)
                self.assertEqual(page.status_code,200)
                self.assertIn(b'text/html',page.headers['Content-Type'].encode())
                self.assertIn(b'This is an example.',page.data)
                self.assertEqual(page.data.count(b'<img '),count)
                self.assertEqual(len(PdfReader(BytesIO(self.client.get(response.location+'/pdf').data)).pages),count)

    def test_preview_images_are_visible_pngs_with_page_bounds(self):
        response=self.client.post('/order',data={**self.form,'package':'deluxe','sample':'yes'})
        for number in (1,2):
            image=self.client.get(response.location+'/page/'+str(number)+'.png')
            self.assertEqual(image.status_code,200)
            self.assertEqual(image.headers['Content-Type'],'image/png')
            self.assertTrue(image.data.startswith(bytes([137])+b'PNG'))
        self.assertEqual(self.client.get(response.location+'/page/0.png').status_code,404)
        self.assertEqual(self.client.get(response.location+'/page/3.png').status_code,404)

    def test_personalized_preview_can_continue_without_retyping_children(self):
        response=self.client.post('/order',data={'child':'Real Child','package':'family','child2':'Sibling','sample':'yes'})
        token=response.location.rsplit('/',1)[1]
        page=self.client.get(response.location)
        self.assertIn(b'Your personalized letter details are already saved.',page.data)
        self.assertEqual(self.client.post('/checkout/'+token,data={}).status_code,400)
        checkout=self.client.post('/checkout/'+token,data={'recipient':'Real Adult','email':'adult@example.com'})
        self.assertEqual(checkout.status_code,303)
        order=app.find_order(token)
        self.assertEqual(order['email'],'adult@example.com')
        self.assertEqual(order['child'],'Real Child')
        self.assertEqual(json.loads(order['details'])['children'][1]['child'],'Sibling')
        self.assertEqual(parse_qs(urlsplit(checkout.location).query)['client_reference_id'][0],order['id'])

    def test_example_cannot_be_purchased_accidentally(self):
        response=self.client.post('/order',data={'sample':'yes','package':'family'})
        token=response.location.rsplit('/',1)[1]
        self.assertEqual(self.client.post('/checkout/'+token,data={'recipient':'Adult','email':'adult@example.com'}).status_code,400)

    def test_checkout_still_requires_adult_details(self):
        self.assertEqual(self.client.post('/order',data={'child':'Avery'}).status_code,400)

    def test_preview_button_skips_purchase_only_validation(self):
        html=self.client.get('/').data.decode()
        import re
        button=re.search(r'<button[^>]*name="sample"[^>]*>',html).group(0)
        self.assertIn('formnovalidate',button)

    def test_package_selection_script_parses_and_switches_packages(self):
        import re,shutil,subprocess
        if not shutil.which('node'):
            self.skipTest('Node required for JavaScript verification')
        html=self.client.get('/').data.decode()
        script=re.search(r'<script>(.*?)</script>',html,re.S).group(1)
        runner=r"""
const vm=require('node:vm');
const script=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const choices=['basic','deluxe','family'].map((value,index)=>({
 value,checked:index===0,dataset:{name:value,price:['6.99','9.99','17.99'][index],available:'yes'},
 addEventListener:function(name,callback){this[name]=callback;}
}));
const sections=['deluxe','family'].map(value=>({dataset:{packageOnly:value}}));
const fields={};
for(const id of ['selected-price','selected-package','buy-button','form-notice','santa-order'])
 fields[id]={addEventListener:function(name,callback){this[name]=callback;}};
const document={getElementById:id=>fields[id],querySelectorAll:selector=>selector.includes('data-package-only')?sections:choices};
vm.runInNewContext(script,{document});
if(fields['selected-price'].textContent!=='$6.99')throw Error('Basic price incorrect');
for(let selected=0;selected<3;selected++){
 choices.forEach((choice,index)=>choice.checked=index===selected);
 choices[selected].change();
 if(fields['selected-price'].textContent!==String.fromCharCode(36)+choices[selected].dataset.price)throw Error('Selected price incorrect');
 for(const section of sections){
  const expected=section.dataset.packageOnly!==choices[selected].value;
  if(section.hidden!==expected||section.disabled!==expected)throw Error('Wrong fields displayed');
 }
}
"""
        subprocess.run(['node','-e',runner],input=json.dumps(script),text=True,check=True,capture_output=True)

if __name__ == '__main__':
    unittest.main()

