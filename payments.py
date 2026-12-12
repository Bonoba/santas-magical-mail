"""Optional $3 / 7-day featured listings via Stripe-hosted Checkout."""
import os
import secrets
import time
from flask import abort, flash, g, redirect, render_template, request, url_for

PRICE_CENTS = 300
DURATION = 7 * 86400

def stripe_secret_key():
    # Support the existing Render setting without exposing or copying its value.
    return (os.environ.get('STRIPE_SECRET_KEY') or
            os.environ.get('YEK_TERCES_EPIRTSS', '')).strip()


def stripe_request(path, data=None, idempotency=None):
    import stripe
    key = stripe_secret_key()
    if not key:
        raise RuntimeError('Payments are not connected yet. Basic job posting is free.')
    client = stripe.StripeClient(key, http_client=stripe.RequestsClient(),
                                stripe_version='2026-11-18.endive', max_network_retries=2)
    if data is None:
        result = client.v1.checkout.sessions.retrieve(path.rsplit('/',1)[1])
    else:
        result = client.v1.checkout.sessions.create(data, options={'idempotency_key': idempotency})
    return result.to_dict()

def register_payments(app, db, login_required, get_job):
    def fulfill(checkout):
        metadata = checkout.get('metadata') or {}
        order = db().execute('SELECT * FROM boost_orders WHERE id=?',(metadata.get('order_id',''),)).fetchone()
        if not order:
            return False
        expected_live = stripe_secret_key().startswith('sk_live_') or stripe_secret_key().startswith('rk_live_')
        if (checkout.get('payment_status') != 'paid' or checkout.get('amount_total') != PRICE_CENTS
            or checkout.get('currency') != 'usd' or checkout.get('mode') != 'payment'
            or checkout.get('client_reference_id') != order['id']
            or checkout.get('livemode') != expected_live
            or str(metadata.get('job_id')) != str(order['job_id'])
            or (order['session_id'] and order['session_id'] != checkout.get('id'))):
            return False
        # Only the first verified delivery activates the boost. Webhook retries do not extend it.
        db().execute('UPDATE boost_orders SET paid=1,expires_at=?,session_id=? WHERE id=? AND paid=0',
                     (int(time.time())+DURATION,checkout['id'],order['id']))
        db().commit()
        return True

    @app.post('/jobs/<int:job_id>/boost')
    @login_required
    def boost(job_id):
        job = get_job(job_id)
        if job['owner_id'] != g.user['id']:
            abort(403)
        if job['status'] != 'open':
            flash('Reopen this job before boosting it.', 'error')
            return redirect(url_for('job_detail',job_id=job_id))
        base = os.environ.get('PUBLIC_BASE_URL','').rstrip('/')
        if not base.startswith('https://') or not stripe_secret_key() or not os.environ.get('STRIPE_WEBHOOK_SECRET'):
            flash('Paid boosts are not connected yet. Your free listing is still searchable.', 'info')
            return redirect(url_for('job_detail',job_id=job_id))
        active = db().execute('SELECT 1 FROM boost_orders WHERE job_id=? AND paid=1 AND expires_at>?',(job_id,int(time.time()))).fetchone()
        if active:
            flash('This job already has an active seven-day boost.', 'info')
            return redirect(url_for('job_detail',job_id=job_id))
        # Reuse an unfinished order and Stripe idempotency key on double submission.
        pending = db().execute('SELECT * FROM boost_orders WHERE job_id=? AND user_id=? AND paid=0 ORDER BY created_at DESC LIMIT 1',
                               (job_id,g.user['id'])).fetchone()
        order_id = pending['id'] if pending else secrets.token_hex(20)
        if not pending:
            db().execute('INSERT INTO boost_orders(id,job_id,user_id) VALUES(?,?,?)',(order_id,job_id,g.user['id']))
            db().commit()
        try:
            if pending and pending['session_id']:
                checkout = stripe_request('checkout/sessions/'+pending['session_id'])
                if checkout.get('status') == 'expired':
                    db().execute('DELETE FROM boost_orders WHERE id=? AND paid=0',(order_id,)); db().commit()
                    flash('The checkout expired. Please try Boost again.', 'info')
                    return redirect(url_for('job_detail',job_id=job_id))
                if checkout.get('status') == 'complete':
                    fulfill(checkout)
                    return redirect(url_for('job_detail',job_id=job_id))
            else:
                checkout = stripe_request('checkout/sessions', {
                    'mode':'payment','integration_identifier':'senior_hustle_wjqlmqra',
                    'branding_settings[display_name]':'Senior Hustle',
                    'success_url':base+'/boost/success?session_id={CHECKOUT_SESSION_ID}',
                    'cancel_url':base+url_for('job_detail',job_id=job_id),
                    'client_reference_id':order_id,'metadata[order_id]':order_id,'metadata[job_id]':job_id,
                    'line_items[0][price_data][currency]':'usd',
                    'line_items[0][price_data][unit_amount]':PRICE_CENTS,
                    'line_items[0][price_data][product_data][name]':'Senior Hustle: 7-day job boost',
                    'line_items[0][quantity]':1},idempotency='boost-'+order_id)
            db().execute('UPDATE boost_orders SET session_id=? WHERE id=?',(checkout['id'],order_id)); db().commit()
            return redirect(checkout['url'],code=303)
        except Exception:
            app.logger.warning('Stripe checkout could not be completed')
            flash('Checkout is temporarily unavailable. Your free job listing is still available.', 'error')
            return redirect(url_for('job_detail',job_id=job_id))

    @app.get('/boost/success')
    @login_required
    def boost_success():
        sid=request.args.get('session_id','')
        order=db().execute('SELECT * FROM boost_orders WHERE session_id=? AND user_id=?',(sid,g.user['id'])).fetchone()
        if not order:
            abort(404)
        try:
            verified=fulfill(stripe_request('checkout/sessions/'+sid))
        except Exception:
            verified=False
        flash('Payment verified! Your job is boosted for seven days.' if verified else
              'Payment is still being verified. Please check back; do not pay again.', 'success' if verified else 'info')
        return redirect(url_for('job_detail',job_id=order['job_id']))

    @app.post('/stripe/webhook')
    def webhook():
        secret=os.environ.get('STRIPE_WEBHOOK_SECRET','')
        if not secret:
            abort(503)
        raw=request.get_data(cache=True)
        import stripe
        try:
            event = stripe.Webhook.construct_event(raw,request.headers.get('Stripe-Signature',''),secret).to_dict()
        except (ValueError, stripe.SignatureVerificationError):
            abort(400)
        if event.get('type') in ('checkout.session.completed','checkout.session.async_payment_succeeded'):
            checkout = stripe_request('checkout/sessions/'+event['data']['object']['id'])
            fulfill(checkout)
        return {'received':True}
