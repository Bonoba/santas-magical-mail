import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import create_app

class MarketplaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.app=create_app({'TESTING':True,'SECRET_KEY':'test-secret','DATABASE':self.tmp.name+'/test.sqlite'})
        self.client=self.app.test_client()
    def tearDown(self):
        self.tmp.cleanup()
    def post(self,client,url,data):
        client.get('/login')
        with client.session_transaction() as session:
            token=session['csrf']
        return client.post(url,data={**data,'csrf':token},follow_redirects=True)
    def join(self,client,email='owner@example.com',confirmed='yes'):
        return self.post(client,'/join',{'name':'Test Neighbor','email':email,'password':'secure-test-password','age_confirmed':confirmed})
    def job(self):
        return self.post(self.client,'/post',{'title':'Garden help needed','description':'Please help weed the front garden for two hours.',
            'category':'Gardening','location':'San Francisco','pay':'25.50','pay_type':'hour','hours':'Two hours next week','no_vehicle':'yes','flexible':'yes'})
    def test_age_csrf_and_member_gates(self):
        self.assertEqual(self.client.get('/jobs').status_code,302)
        self.assertEqual(self.client.post('/join',data={}).status_code,400)
        result=self.join(self.client,confirmed='')
        self.assertIn(b'Please confirm your age',result.data)
        with self.client.session_transaction() as session:
            self.assertNotIn('uid',session)
        self.join(self.client)
        self.assertEqual(self.client.get('/jobs').status_code,200)
    def test_shared_jobs_filters_messages_and_ownership(self):
        self.join(self.client); self.job()
        worker=self.app.test_client(); self.join(worker,'worker@example.com')
        self.assertIn(b'Garden help needed',worker.get('/jobs?q=garden&location=Francisco&min_pay=25&no_vehicle=1').data)
        self.assertNotIn(b'Garden help needed',worker.get('/jobs?min_pay=30').data)
        self.assertNotIn(b'Garden help needed',worker.get('/jobs?pay_type=job').data)
        self.assertNotIn(b'owner@example.com',worker.get('/jobs/1').data)
        self.assertEqual(self.post(worker,'/jobs/1/status',{'status':'closed'}).status_code,403)
        self.post(worker,'/jobs/1/message',{'body':'I can help on Tuesday.'})
        self.assertIn(b'I can help on Tuesday.',self.client.get('/messages').data)
        self.post(self.client,'/jobs/1/message',{'recipient_id':'2','body':'Tuesday works for me.'})
        self.assertIn(b'Tuesday works for me.',worker.get('/messages').data)
        stranger=self.app.test_client(); self.join(stranger,'stranger@example.com')
        self.assertNotIn(b'Tuesday works for me.',stranger.get('/messages').data)
        self.assertEqual(self.post(stranger,'/jobs/1/message',{'recipient_id':'2','body':'Unauthorized message'}).status_code,403)
        self.post(self.client,'/jobs/1/status',{'status':'closed'})
        self.assertNotIn(b'Garden help needed',worker.get('/jobs').data)
        self.assertEqual(self.post(worker,'/jobs/1/message',{'body':'Is this still open?'}).status_code,403)
        self.assertIn(b'Garden help needed',self.client.get('/jobs?mine=1').data)
    def test_validation_and_html_escaping(self):
        self.join(self.client)
        bad=self.post(self.client,'/post',{'title':'bad','pay':'nan'})
        self.assertIn(b'Title must contain',bad.data)
        self.job()
        with self.app.app_context():
            from database import Database
            conn=Database(self.app.config['DATABASE'])
            conn.execute('UPDATE jobs SET title=? WHERE id=1',('<script>alert(1)</script>',)); conn.commit(); conn.close()
        response=self.client.get('/jobs/1')
        self.assertNotIn(b'<script>alert(1)</script>',response.data)
        self.assertIn(b'&lt;script&gt;',response.data)
    @patch.dict(os.environ,{'STRIPE_SECRET_KEY':'sk_test_unit','STRIPE_WEBHOOK_SECRET':'whsec_unit','PUBLIC_BASE_URL':'https://example.com'})
    def test_paid_boost_verification_and_webhook_replay(self):
        self.join(self.client); self.job()
        with patch('payments.stripe_request',return_value={'id':'cs_test_unit','url':'https://checkout.stripe.com/test'}):
            self.client.get('/jobs/1')
            with self.client.session_transaction() as session:
                token=session['csrf']
            result=self.client.post('/jobs/1/boost',data={'csrf':token})
            self.assertEqual(result.status_code,303)
        from database import Database
        conn=Database(self.app.config['DATABASE'])
        order=conn.execute('SELECT * FROM boost_orders').fetchone()
        checkout={'id':'cs_test_unit','payment_status':'paid','amount_total':300,'currency':'usd','mode':'payment','livemode':False,
                  'client_reference_id':order['id'],'metadata':{'order_id':order['id'],'job_id':'1'}}
        def webhook(obj,signature=True):
            raw=json.dumps({'type':'checkout.session.completed','data':{'object':obj}}).encode()
            timestamp=str(int(time.time()))
            digest=hmac.new(b'whsec_unit',timestamp.encode()+b'.'+raw,hashlib.sha256).hexdigest()
            with patch('payments.stripe_request', return_value=obj):
                return self.client.post('/stripe/webhook',data=raw,content_type='application/json',headers={'Stripe-Signature':f't={timestamp},v1={digest if signature else "bad"}'})
        self.assertEqual(webhook(checkout,False).status_code,400)
        self.assertEqual(webhook({**checkout,'amount_total':1}).status_code,200)
        self.assertEqual(conn.execute('SELECT paid FROM boost_orders').fetchone()['paid'],0)
        self.assertEqual(webhook(checkout).status_code,200)
        first=conn.execute('SELECT * FROM boost_orders').fetchone()
        self.assertEqual(first['paid'],1)
        self.assertGreater(first['expires_at'],time.time()+6*86400)
        webhook(checkout)
        self.assertEqual(conn.execute('SELECT * FROM boost_orders').fetchone()['expires_at'],first['expires_at'])
        self.assertIn(b'Paid boost',self.client.get('/jobs').data)
        conn.close()
    @patch.dict(os.environ, {'STRIPE_SECRET_KEY': '', 'YEK_TERCES_EPIRTSS': 'rk_live_unit',
                            'STRIPE_WEBHOOK_SECRET': 'whsec_unit', 'PUBLIC_BASE_URL': 'https://example.com'})
    def test_existing_render_key_checkout_and_live_fulfillment(self):
        from payments import stripe_secret_key
        from database import Database
        self.assertEqual(stripe_secret_key(), 'rk_live_unit')
        with patch.dict(os.environ, {'STRIPE_SECRET_KEY': 'sk_test_preferred'}):
            self.assertEqual(stripe_secret_key(), 'sk_test_preferred')
        self.join(self.client); self.job()
        page = self.client.get('/jobs/1')
        self.assertIn('https://checkout.stripe.com', page.headers['Content-Security-Policy'])
        self.assertNotIn(b'Paid boosts are not connected', page.data)
        with self.client.session_transaction() as session:
            token = session['csrf']
        with patch('stripe.StripeClient') as sdk:
            sdk.return_value.v1.checkout.sessions.create.return_value.to_dict.return_value = {
                'id': 'cs_live_unit', 'url': 'https://checkout.stripe.com/unit'}
            result = self.client.post('/jobs/1/boost', data={'csrf': token})
            self.assertEqual(result.status_code, 303)
            self.assertEqual(result.location, 'https://checkout.stripe.com/unit')
            self.assertEqual(sdk.call_args.args[0], 'rk_live_unit')
            params = sdk.return_value.v1.checkout.sessions.create.call_args.args[0]
            self.assertEqual(params['line_items[0][price_data][unit_amount]'], 300)
            self.assertEqual(params['branding_settings[display_name]'], 'Senior Hustle')
        conn = Database(self.app.config['DATABASE'])
        order = conn.execute('SELECT * FROM boost_orders').fetchone()
        checkout = {'id': 'cs_live_unit', 'payment_status': 'paid', 'amount_total': 300,
                    'currency': 'usd', 'mode': 'payment', 'livemode': True,
                    'client_reference_id': order['id'], 'metadata': {'order_id': order['id'], 'job_id': '1'}}
        with patch('payments.stripe_request', return_value=checkout):
            self.client.get('/boost/success?session_id=cs_live_unit')
        self.assertEqual(conn.execute('SELECT paid FROM boost_orders').fetchone()['paid'], 1)
        conn.close()

    def test_community_categories_privacy_reports_and_blocks(self):
        self.assertEqual(self.client.get('/community').status_code,302)
        self.join(self.client)
        response=self.post(self.client,'/community/new',{'kind':'Dating','title':'Coffee and conversation',
            'body':'I enjoy walks and coffee and would like to meet someone new.', 'location':'San Francisco','schedule':'Weekend afternoon'})
        self.assertIn(b'Coffee and conversation',response.data)
        visitor=self.app.test_client(); self.join(visitor,'social@example.com')
        self.assertIn(b'Coffee and conversation',visitor.get('/community?kind=Dating').data)
        self.assertNotIn(b'Coffee and conversation',visitor.get('/community?kind=Activities').data)
        self.assertNotIn(b'owner@example.com',visitor.get('/community/1').data)
        self.post(visitor,'/community/1/message',{'body':'Hello! Would Saturday afternoon work?'})
        self.assertIn(b'Saturday afternoon',self.client.get('/community/messages').data)
        stranger=self.app.test_client(); self.join(stranger,'other@example.com')
        self.assertNotIn(b'Saturday afternoon',stranger.get('/community/messages').data)
        self.assertEqual(self.post(stranger,'/community/1/close',{}).status_code,403)
        self.assertEqual(self.post(stranger,'/community/1/message',{'recipient_id':'2','body':'This should be rejected'}).status_code,403)
        self.post(visitor,'/community/1/report',{'reason':'Please review this invitation for misleading details.'})
        self.post(self.client,'/community/block/2',{})
        self.assertEqual(visitor.get('/community/1').status_code,404)
        self.assertNotIn(b'Saturday afternoon',self.client.get('/community/messages').data)
        self.post(self.client,'/community/block/2',{'unblock':'yes'})
        self.assertIn(b'Saturday afternoon',self.client.get('/community/messages').data)

    def test_persistence_and_login(self):
        self.join(self.client); self.job()
        self.post(self.client,'/logout',{})
        response=self.post(self.client,'/login',{'email':'owner@example.com','password':'wrong'})
        self.assertIn(b'did not match',response.data)
        app2=create_app({'TESTING':True,'SECRET_KEY':'test-secret','DATABASE':self.app.config['DATABASE']})
        client=app2.test_client()
        self.post(client,'/login',{'email':'owner@example.com','password':'secure-test-password'})
        self.assertIn(b'Garden help needed',client.get('/jobs').data)

if __name__=='__main__':
    unittest.main()
