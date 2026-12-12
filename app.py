"""Senior Hustle: a shared, SQLite-backed marketplace for adults 55+."""
import os
import re
import secrets
import sqlite3
import psycopg
from werkzeug.exceptions import ServiceUnavailable
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path
from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from database import Database
from payments import stripe_secret_key
from community import SCHEMA as COMMUNITY_SCHEMA, register_community
from werkzeug.security import check_password_hash, generate_password_hash

CATEGORY_ICONS = {'Gardening':'🌻','Pet care':'🐾','Errands':'🛒','Cleaning':'🧹','Home help':'🛠️','Computer help':'💻','Other':'🤝'}
CATEGORIES = ('Gardening', 'Pet care', 'Errands', 'Cleaning', 'Home help', 'Computer help', 'Other')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
 password TEXT NOT NULL, age_confirmed INTEGER NOT NULL CHECK(age_confirmed=1),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS jobs (
 id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
 title TEXT NOT NULL, description TEXT NOT NULL, category TEXT NOT NULL,
 location TEXT NOT NULL, pay_cents INTEGER NOT NULL CHECK(pay_cents>0),
 pay_type TEXT NOT NULL CHECK(pay_type IN ('hour','job')), hours TEXT NOT NULL,
 no_vehicle INTEGER NOT NULL DEFAULT 0, flexible INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','closed')),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS jobs_status_category ON jobs(status, category);
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
 sender_id INTEGER NOT NULL REFERENCES users(id), recipient_id INTEGER NOT NULL REFERENCES users(id),
 body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS attempts (key TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_key ON attempts(key,at);
CREATE TABLE IF NOT EXISTS boost_orders (
 id TEXT PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
 user_id INTEGER NOT NULL REFERENCES users(id), session_id TEXT UNIQUE,
 paid INTEGER NOT NULL DEFAULT 0, expires_at BIGINT NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);

'''


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(DATABASE=os.environ.get('DATABASE_URL') or os.environ.get('DATABASE_PATH', str(Path(app.instance_path)/'senior-hustle.sqlite')),
        SECRET_KEY=os.environ.get('SECRET_KEY'), SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE') == '1',
        PERMANENT_SESSION_LIFETIME=timedelta(days=7), MAX_CONTENT_LENGTH=32_768)
    if config:
        app.config.update(config)
    is_postgres = app.config['DATABASE'].startswith(('postgres://','postgresql://'))
    if os.environ.get('RENDER') and not is_postgres and not app.config.get('TESTING'):
        raise RuntimeError('Set DATABASE_URL to a persistent PostgreSQL database before deploying on Render.')
    if not is_postgres:
        Path(app.config['DATABASE']).parent.mkdir(parents=True, exist_ok=True)
    if is_postgres and not app.config['SECRET_KEY']:
        raise RuntimeError('Set SECRET_KEY when using a hosted database.')
    if not app.config['SECRET_KEY']:
        # Persist the development key so restarts do not invalidate sessions.
        key_path = Path(app.config['DATABASE']).with_suffix('.key')
        try:
            fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, 'w') as handle:
                handle.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        app.config['SECRET_KEY'] = key_path.read_text()
    if os.environ.get('DATABASE_MANAGED') != '1':
        conn = Database(app.config['DATABASE'])
        conn.initialize(SCHEMA + COMMUNITY_SCHEMA)
        conn.close()

    def db():
        if 'db' not in g:
            g.db = Database(app.config['DATABASE'])
        return g.db

    @app.teardown_appcontext
    def close_db(error):
        conn = g.pop('db', None)
        if conn is not None:
            conn.close()

    @app.before_request
    def prepare():
        g.user = db().execute('SELECT id,name FROM users WHERE id=?', (session.get('uid'),)).fetchone() if session.get('uid') else None
        session.setdefault('csrf', secrets.token_hex(32))
        if request.method == 'POST' and request.path != '/stripe/webhook':
            token = request.form.get('csrf', '')
            if not secrets.compare_digest(token, session['csrf']):
                abort(400, 'This form expired. Reload the page and try again.')

    @app.after_request
    def headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; img-src 'self' data:; form-action 'self' https://checkout.stripe.com; frame-ancestors 'none'; base-uri 'self'"
        return response

    @app.context_processor
    def common():
        return {'category_icons': CATEGORY_ICONS, 'categories': CATEGORIES, 'current_user': g.user, 'payments_ready': bool(stripe_secret_key() and os.environ.get('PUBLIC_BASE_URL') and os.environ.get('STRIPE_WEBHOOK_SECRET')), 'now': int(time.time())}

    def login_required(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not g.user:
                flash('Please sign in to use Senior Hustle.', 'info')
                return redirect(url_for('login'))
            return fn(*args, **kwargs)
        return wrapped

    def rate_limit(key, limit):
        now = int(time.time())
        conn = db()
        conn.execute('DELETE FROM attempts WHERE at < ?', (now-900,))
        count = conn.execute('SELECT count(*) AS total FROM attempts WHERE key=? AND at>=?', (key,now-900)).fetchone()['total']
        if count >= limit:
            conn.commit()
            abort(429, 'Too many attempts. Please try again in 15 minutes.')
        conn.execute('INSERT INTO attempts VALUES (?,?)', (key,now))
        conn.commit()

    def field(name, low=1, high=200):
        value = request.form.get(name, '').strip()
        if not low <= len(value) <= high:
            raise ValueError(f'{name.replace("_", " ").capitalize()} must contain {low}–{high} characters.')
        return value

    @app.route('/')
    def home():
        if g.user:
            return redirect(url_for('jobs'))
        return render_template('welcome.html')

    @app.route('/join', methods=['GET','POST'])
    def join():
        if request.method == 'POST':
            rate_limit('join:'+request.remote_addr, 10)
            try:
                name = field('name', 2, 60)
                email = field('email', 3, 254).lower()
                if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
                    raise ValueError('Please enter a valid email address.')
                password = field('password', 12, 128)
                if request.form.get('age_confirmed') != 'yes':
                    raise ValueError('Senior Hustle membership is for adults 55 and older. Please confirm your age to join.')
                conn = db()
                cur = conn.execute('INSERT INTO users(name,email,password,age_confirmed) VALUES (?,?,?,1)',
                                   (name,email,generate_password_hash(password)))
                conn.commit()
                session.clear()
                session.update(uid=cur.lastrowid,csrf=secrets.token_hex(32))
                session.permanent = True
                flash('Welcome! You can find work or post a job.', 'success')
                return redirect(url_for('jobs'))
            except (ValueError, sqlite3.IntegrityError) as error:
                flash(str(error) if isinstance(error,ValueError) else 'Could not create this account. Try signing in or use another email.', 'error')
        return render_template('auth.html', joining=True)

    @app.route('/login', methods=['GET','POST'])
    def login():
        if request.method == 'POST':
            rate_limit('login:'+request.form.get('email','').strip().lower()[:254]+':'+request.remote_addr, 20)
            user = db().execute('SELECT * FROM users WHERE email=?', (request.form.get('email','').strip().lower(),)).fetchone()
            password = request.form.get('password','')
            valid = check_password_hash(user['password'], password) if user and len(password)<=128 else False
            if valid:
                session.clear()
                session.update(uid=user['id'],csrf=secrets.token_hex(32))
                session.permanent = True
                return redirect(url_for('jobs'))
            flash('Email or password did not match. Please try again.', 'error')
        return render_template('auth.html', joining=False)

    @app.post('/logout')
    def logout():
        session.clear()
        return redirect(url_for('home'))

    @app.get('/jobs')
    @login_required
    def jobs():
        filters = {key: request.args.get(key,'').strip() for key in ('q','location','category','min_pay','pay_type','no_vehicle','flexible','mine')}
        sql = 'SELECT jobs.*, users.name FROM jobs JOIN users ON users.id=jobs.owner_id WHERE 1=1'
        params = []
        if filters['mine']:
            sql += ' AND owner_id=?'
            params.append(g.user['id'])
        else:
            sql += " AND status='open'"
        for key, clause in [('q', '(title LIKE ? OR description LIKE ?)'), ('location', 'location LIKE ?')]:
            if filters[key]:
                sql += ' AND '+clause
                params.extend(['%'+filters[key]+'%'] * (2 if key=='q' else 1))
        if filters['category'] in CATEGORIES:
            sql += ' AND category=?'; params.append(filters['category'])
        if filters['pay_type'] in ('hour','job'):
            sql += ' AND pay_type=?'; params.append(filters['pay_type'])
        if filters['min_pay']:
            try:
                value = float(filters['min_pay'])
                if not 0 <= value <= 1000000:
                    raise ValueError()
                sql += ' AND pay_cents>=?'; params.append(round(value*100))
            except (ValueError,OverflowError):
                flash('Minimum pay must be a number from 0 to 1,000,000.', 'error')
        for key in ('no_vehicle','flexible'):
            if filters[key]:
                sql += ' AND '+key+'=1'
        sql += ' ORDER BY CASE WHEN EXISTS(SELECT 1 FROM boost_orders b WHERE b.job_id=jobs.id AND b.paid=1 AND b.expires_at>?) THEN 0 ELSE 1 END, jobs.id DESC LIMIT 200'
        params.append(int(time.time()))
        rows = db().execute(sql,params).fetchall()
        boosted = {row['job_id'] for row in db().execute('SELECT job_id FROM boost_orders WHERE paid=1 AND expires_at>?',(int(time.time()),)).fetchall()}
        g.boosted = boosted
        return render_template('jobs.html', jobs=rows, filters=filters, boosted=boosted)

    @app.route('/post', methods=['GET','POST'])
    @login_required
    def post_job():
        if request.method == 'POST':
            try:
                title = field('title', 5, 100)
                description = field('description', 20, 3000)
                category = field('category')
                location = field('location', 2, 100)
                hours = field('hours', 2, 160)
                pay_type = field('pay_type')
                if category not in CATEGORIES or pay_type not in ('hour','job'):
                    raise ValueError('Choose a job type and pay basis from the list.')
                try:
                    from decimal import Decimal, InvalidOperation
                    pay = Decimal(request.form.get('pay',''))
                    if not pay.is_finite() or not Decimal('0.01') <= pay <= Decimal('1000000'):
                        raise InvalidOperation()
                    cents = int((pay*100).quantize(Decimal('1')))
                except (InvalidOperation, ValueError):
                    raise ValueError('Enter pay between $0.01 and $1,000,000.')
                rate_limit('post:'+str(g.user['id']),20)
                conn=db()
                cur=conn.execute('''INSERT INTO jobs(owner_id,title,description,category,location,pay_cents,pay_type,hours,no_vehicle,flexible)
                    VALUES (?,?,?,?,?,?,?,?,?,?)''',(g.user['id'],title,description,category,location,cents,pay_type,hours,
                    int(request.form.get('no_vehicle')=='yes'),int(request.form.get('flexible')=='yes')))
                conn.commit()
                flash('Your job is posted and searchable by members.', 'success')
                return redirect(url_for('job_detail',job_id=cur.lastrowid))
            except ValueError as error:
                flash(str(error),'error')
        return render_template('post.html')

    def get_job(job_id):
        job=db().execute('SELECT jobs.*,users.name FROM jobs JOIN users ON users.id=jobs.owner_id WHERE jobs.id=?',(job_id,)).fetchone()
        if not job:
            abort(404)
        return job

    @app.get('/jobs/<int:job_id>')
    @login_required
    def job_detail(job_id):
        return render_template('detail.html',job=get_job(job_id))

    @app.post('/jobs/<int:job_id>/status')
    @login_required
    def job_status(job_id):
        job=get_job(job_id)
        if job['owner_id'] != g.user['id']:
            abort(403)
        status = request.form.get('status')
        if status not in ('open','closed'):
            abort(400)
        db().execute('UPDATE jobs SET status=? WHERE id=?',(status,job_id)); db().commit()
        flash('Job reopened.' if status=='open' else 'Job closed. It no longer appears in searches.', 'success')
        return redirect(url_for('job_detail',job_id=job_id))

    @app.post('/jobs/<int:job_id>/message')
    @login_required
    def send_message(job_id):
        job=get_job(job_id)
        try:
            recipient=int(request.form.get('recipient_id',job['owner_id']))
            if recipient == g.user['id']:
                raise ValueError('You cannot send a message to yourself.')
            if g.user['id'] != job['owner_id']:
                if recipient != job['owner_id'] or job['status']!='open':
                    abort(403)
            elif not db().execute('SELECT 1 FROM messages WHERE job_id=? AND sender_id=? AND recipient_id=?',
                                (job_id,recipient,g.user['id'])).fetchone():
                abort(403)
            body=field('body', 5, 2000)
            rate_limit('message:'+str(g.user['id']),40)
            db().execute('INSERT INTO messages(job_id,sender_id,recipient_id,body) VALUES(?,?,?,?)',
                         (job_id,g.user['id'],recipient,body)); db().commit()
            flash('Message sent. Check Messages for replies.', 'success')
        except (ValueError, sqlite3.IntegrityError) as error:
            flash(str(error) if isinstance(error,ValueError) else 'Unable to send this message.', 'error')
        return redirect(url_for('inbox'))

    @app.get('/messages')
    @login_required
    def inbox():
        messages=db().execute('''SELECT messages.*, jobs.title, users.name AS sender_name, recipient.name AS recipient_name
            FROM messages JOIN jobs ON jobs.id=messages.job_id JOIN users ON users.id=messages.sender_id
            JOIN users AS recipient ON recipient.id=messages.recipient_id
            WHERE sender_id=? OR recipient_id=? ORDER BY messages.id DESC LIMIT 200''',(g.user['id'],g.user['id'])).fetchall()
        return render_template('messages.html',messages=messages)

    register_community(app, db, login_required, field, rate_limit)

    from payments import register_payments
    register_payments(app, db, login_required, get_job)

    @app.get('/health')
    def health():
        db().execute('SELECT 1').fetchone()
        return {'status':'ok'}

    @app.errorhandler(psycopg.OperationalError)
    def database_unavailable(error):
        g.user = getattr(g, 'user', None)
        return render_template('error.html',error=ServiceUnavailable(description='We’re getting the community ready. Please try again shortly.')),503

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(429)
    def error_page(error):
        return render_template('error.html',error=error),error.code

    return app

if __name__ == '__main__':
    create_app().run(host='127.0.0.1',port=int(os.environ.get('PORT','8000')))
