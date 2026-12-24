import os, sqlite3, uuid, io, secrets, json
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from flask import Flask, render_template, request, redirect, url_for, send_file, abort, jsonify
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import simpleSplit

BASE=Path(__file__).resolve().parent
for font_name, filename in (
    ('SantaSerif', 'DejaVuSerif.ttf'),
    ('SantaSerifBold', 'DejaVuSerif-Bold.ttf'),
    ('SantaSerifItalic', 'DejaVuSerif-Italic.ttf'),
    ('SantaSerifBoldItalic', 'DejaVuSerif-BoldItalic.ttf'),
):
    pdfmetrics.registerFont(TTFont(font_name, str(BASE / 'fonts' / filename)))
app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH']=12000
DB=BASE/'orders.sqlite3'
PACKAGES = {
    'basic': {'name': 'Magical PDF Letter', 'price_cents': 699, 'price': '6.99',
              'url_env': 'STRIPE_PAYMENT_LINK_URL', 'id_env': 'STRIPE_PAYMENT_LINK_ID',
              'description': 'One personalized, printable Santa letter.',
              'filename': 'Santa_Letter.pdf'},
    'deluxe': {'name': 'Deluxe Santa Letter', 'price_cents': 999, 'price': '9.99',
               'url_env': 'STRIPE_PAYMENT_LINK_DELUXE_URL', 'id_env': 'STRIPE_PAYMENT_LINK_DELUXE_ID',
               'description': 'Extra personalization, a premium festive design, and a Nice List certificate.',
               'filename': 'Santa_Deluxe_Letter_and_Certificate.pdf'},
    'family': {'name': 'Family Christmas Bundle', 'price_cents': 1799, 'price': '17.99',
               'url_env': 'STRIPE_PAYMENT_LINK_FAMILY_URL', 'id_env': 'STRIPE_PAYMENT_LINK_FAMILY_ID',
               'description': 'Up to three personalized Santa letters, one for each child.',
               'filename': 'Santa_Family_Letters.pdf'},
}

def payment_link_url(package='basic'):
    value = os.environ.get(PACKAGES[package]['url_env'], '').strip()
    parsed = urlsplit(value)
    if parsed.scheme == 'https' and parsed.netloc == 'buy.stripe.com' and not parsed.query and not parsed.fragment:
        return value
    return ''

def payments_ready(package='basic'):
    if os.environ.get('STRIPE_MODE') == 'live' and not os.environ.get('DATABASE_URL'):
        return False
    return bool(payment_link_url(package) and os.environ.get(PACKAGES[package]['id_env'])
                and os.environ.get('STRIPE_WEBHOOK_SECRET'))

class PostgresOrders:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, parameters=()):
        return self.connection.execute(statement.replace('?', '%s'), parameters)


@contextmanager
def db():
    database_url = os.environ.get('DATABASE_URL')
    if database_url:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(database_url, row_factory=dict_row, connect_timeout=5) as connection:
            yield PostgresOrders(connection)
    else:
        with closing(sqlite3.connect(DB)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                yield connection


def init():
    with db() as connection:
        using_postgres = bool(os.environ.get('DATABASE_URL'))
        if using_postgres:
            connection.execute('SELECT pg_advisory_xact_lock(19860514)')
        connection.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY, token TEXT UNIQUE NOT NULL, child TEXT NOT NULL,
                age TEXT, accomplishment TEXT, wish TEXT, recipient TEXT NOT NULL,
                email TEXT NOT NULL, postal_address TEXT, paid INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL, session_id TEXT, package TEXT NOT NULL DEFAULT 'basic',
                details TEXT NOT NULL DEFAULT '{}'
            )
        """)
        if not using_postgres:
            columns = {row[1] for row in connection.execute('PRAGMA table_info(orders)')}
            if 'package' not in columns:
                connection.execute("ALTER TABLE orders ADD COLUMN package TEXT NOT NULL DEFAULT 'basic'")
            if 'details' not in columns:
                connection.execute("ALTER TABLE orders ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
init()

def field(key, limit=120):
    return ' '.join(request.form.get(key,'').strip().split())[:limit]

def fit_font(p, text, font, maximum, width):
    size = maximum
    while p.stringWidth(text, font, size) > width and size > 8:
        size -= 0.5
    return size

def wrap_text(text, font, size, width):
    words=[]
    for word in text.split():
        piece=''
        for character in word:
            if piece and pdfmetrics.stringWidth(piece+character,font,size)>width:
                words.append(piece);piece=''
            piece+=character
        if piece:
            words.append(piece)
    return simpleSplit(' '.join(words),font,size,width)

def star(p, x, y, radius, color):
    from math import cos, sin, pi
    path = p.beginPath()
    for i in range(10):
        angle = pi / 2 + i * pi / 5
        r = radius if i % 2 == 0 else radius * 0.43
        point = (x + cos(angle) * r, y + sin(angle) * r)
        if i == 0:
            path.moveTo(*point)
        else:
            path.lineTo(*point)
    path.close()
    p.setFillColor(color)
    p.drawPath(path, fill=1, stroke=0)

def page_frame(p, premium=False):
    gold, green, red = HexColor('#b88b3f'), HexColor('#174c3c'), HexColor('#9b2530')
    p.setFillColor(HexColor('#fffaf0'))
    p.rect(0, 0, 612, 792, fill=1, stroke=0)
    for inset in (24, 30):
        p.setStrokeColor(gold if inset == 24 else green)
        p.setLineWidth(2 if inset == 24 else .7)
        p.roundRect(inset, inset, 612-2*inset, 792-2*inset, 12, fill=0, stroke=1)
    for x, y in ((54,736), (558,736), (54,56), (558,56)):
        p.setFillColor(red); p.circle(x,y,8,fill=1,stroke=0)
        p.setFillColor(green); p.circle(x+12,y+7,5,fill=1,stroke=0)
        p.setFillColor(gold); p.circle(x-9,y+10,3,fill=1,stroke=0)
    if premium:
        p.setStrokeColor(gold)
        p.setLineWidth(.5)
        p.roundRect(37,37,538,718,8,fill=0,stroke=1)
        for x in range(94, 550, 35):
            star(p, x, 747, 3.5, gold)
        # Evergreen branches, berries, and hanging ornaments drawn as original vector art.
        for left in (True, False):
            x, direction = (45, 1) if left else (567, -1)
            p.setStrokeColor(green); p.setLineWidth(1.2)
            p.line(x, 710, x+direction*40, 750)
            for i in range(6):
                xx, yy = x+direction*i*6, 710+i*6
                p.line(xx, yy, xx+direction*13, yy+3)
                p.line(xx, yy, xx+direction*3, yy+13)
            p.setStrokeColor(gold); p.line(x+direction*9, 704, x+direction*9, 670)
            p.setFillColor(red); p.circle(x+direction*9, 661, 9, fill=1,stroke=0)
            p.setStrokeColor(gold); p.circle(x+direction*9, 661, 6, fill=0,stroke=1)
        # Decorated tree and ribbon-wrapped presents in the lower margin.
        x=476
        p.setFillColor(HexColor('#744b2b')); p.rect(x-4,99,8,27,fill=1,stroke=0)
        for yy, half in ((110,32),(130,25),(148,17)):
            path=p.beginPath(); path.moveTo(x-half,yy);path.lineTo(x,yy+39);path.lineTo(x+half,yy);path.close()
            p.setFillColor(green); p.drawPath(path,fill=1,stroke=0)
        star(p,x,190,8,gold)
        for xx, yy in ((465,126),(486,119),(474,144),(481,157)):
            p.setFillColor(red);p.circle(xx,yy,3,fill=1,stroke=0)
        for xx, yy, size, color in ((424,102,24,red),(502,101,20,green)):
            p.setFillColor(color);p.rect(xx,yy,size,size,fill=1,stroke=0)
            p.setStrokeColor(gold);p.setLineWidth(2)
            p.line(xx+size/2,yy,xx+size/2,yy+size)
            p.line(xx,yy+size*.65,xx+size,yy+size*.65)
    return red, green, gold

def watermark(p, sample):
    if sample:
        p.saveState();p.translate(306,400);p.rotate(35)
        p.setFillColor(HexColor('#d4aaa8'));p.setFont('Helvetica-Bold',65)
        p.drawCentredString(0,0,'SAMPLE');p.restoreState()

def draw_letter(p, child, sample=False, deluxe=False, extras=None):
    extras = extras or {}
    red,green,gold=page_frame(p,deluxe)
    p.setFillColor(green);p.setFont('SantaSerifBold',fit_font(p,'THE NORTH POLE POST OFFICE','SantaSerifBold',25,470))
    p.drawCentredString(306,711,'THE NORTH POLE POST OFFICE')
    p.setFillColor(red);p.setFont('SantaSerifItalic',15)
    p.drawCentredString(306,687,'A Special Christmas Keepsake' if deluxe else 'Official Correspondence from Santa Claus')
    p.setStrokeColor(gold);p.line(95,674,517,674)
    p.setFillColor(green);p.setFont('SantaSerifBold',10)
    p.drawString(69,648,'NORTH POLE - CHRISTMAS EXPRESS')
    p.drawRightString(543,648,'December 2026')
    greeting='Dear '+child['child']+','
    p.setFillColor(red);p.setFont('SantaSerifBold',fit_font(p,greeting,'SantaSerifBold',17,475))
    p.drawString(69,613,greeting)
    paragraphs=['Ho, ho, ho! What a wonderful surprise to write to you from my snowy workshop at the North Pole! The elves have been busy preparing for Christmas, and your name brought a great big smile to my face.']
    if child.get('accomplishment'):
        paragraphs.append('I heard something especially wonderful about you: '+child['accomplishment'].rstrip('. ')+'. You should be very proud of yourself!')
    else:
        paragraphs.append('I hope you know how special you are. Every kind word and thoughtful deed helps make the world a little brighter.')
    if child.get('wish'):
        paragraphs.append('The elves told me you have been dreaming about '+child['wish'].rstrip('. ')+'. They love hearing about your Christmas wishes!')
    if deluxe and extras.get('activity'):
        paragraphs.append('I also heard how much you enjoy '+extras['activity'].rstrip('. ')+'. Keep exploring the things that make you happy!')
    if deluxe and extras.get('message'):
        paragraphs.append('Here is a special thought for you this Christmas: '+extras['message'].rstrip('. ')+'.')
    if deluxe:
        paragraphs.append('There is a little something extra with this letter: your very own Nice List certificate, made especially for you to keep!')
    paragraphs.append('Remember, the greatest Christmas magic is found in kindness, laughter, and time spent with people who love you. Keep that wonderful sparkle in your heart!')
    size=13
    while True:
        lines=[wrap_text(txt,'SantaSerif',size,475) for txt in paragraphs]
        height=sum(len(group)*size*1.45+9 for group in lines)
        if height<=362 or size<=9:
            break
        size-=.5
    y=576
    p.setFillColor(HexColor('#283b34'));p.setFont('SantaSerif',size)
    for group in lines:
        for line in group:
            p.drawString(69,y,line);y-=size*1.45
        y-=9
    y=min(y-8,350)
    p.setFillColor(green);p.setFont('SantaSerifItalic',15);p.drawString(69,y-5,'With warmest Christmas wishes,')
    p.setFillColor(red);p.setFont('SantaSerifBoldItalic',26);p.drawString(69,y-43,'Santa Claus')
    p.setFillColor(gold);p.setFont('SantaSerifBold',9);p.drawString(69,y-65,'NORTH POLE - OFFICIAL SANTA MAIL')
    p.setStrokeColor(gold);p.line(69,88,543,88)
    p.setFont('SantaSerifItalic',10);p.setFillColor(green)
    p.drawCentredString(306,69,'Made especially for you - A little Christmas magic to keep')
    watermark(p,sample);p.showPage()

def draw_certificate(p, child, sample=False):
    red,green,gold=page_frame(p,True)
    star(p,306,676,27,gold)
    p.setFillColor(green);p.setFont('SantaSerifBold',13)
    p.drawCentredString(306,622,'THE NORTH POLE HONORS')
    p.setFillColor(red);p.setFont('SantaSerifBold',34)
    p.drawCentredString(306,570,'NICE LIST')
    p.setFillColor(green);p.setFont('SantaSerif',22)
    p.drawCentredString(306,537,'Certificate of Christmas Kindness')
    p.setStrokeColor(gold);p.line(118,512,494,512)
    p.setFillColor(green);p.setFont('SantaSerifItalic',16)
    p.drawCentredString(306,470,'This special certificate belongs to')
    name=child['child']
    p.setFillColor(red);p.setFont('SantaSerifBoldItalic',fit_font(p,name,'SantaSerifBoldItalic',36,450))
    p.drawCentredString(306,414,name)
    p.setFillColor(HexColor('#283b34'));p.setFont('SantaSerif',15)
    text='For sharing kindness, trying new things, and bringing a little extra joy to the world.'
    y=360
    for line in simpleSplit(text,'SantaSerif',15,398):
        p.drawCentredString(306,y,line);y-=24
    p.setFillColor(green);p.setFont('SantaSerifItalic',14)
    p.drawCentredString(306,283,'Keep believing in the magic of being you.')
    p.setFillColor(red);p.setFont('SantaSerifBoldItalic',28)
    p.drawString(86,207,'Santa Claus')
    p.setFillColor(green);p.setFont('SantaSerif',11)
    p.drawString(86,180,'North Pole - Christmas 2026')
    p.setStrokeColor(gold);p.line(80,88,532,88)
    p.setFont('SantaSerifItalic',10);p.drawCentredString(306,69,'An official keepsake from Santa\'s Magical Mail')
    watermark(p,sample);p.showPage()

def order_details(order):
    try:
        return json.loads(order['details'])
    except (KeyError,IndexError,TypeError,ValueError):
        return {}

def pdf_for(order,sample=False):
    details=order_details(order)
    children=details.get('children') or [dict(order)]
    package=order['package'] if 'package' in order.keys() else 'basic'
    buf=io.BytesIO();p=canvas.Canvas(buf,pagesize=(612,792))
    p.setTitle(PACKAGES[package]['name'])
    for child in children:
        draw_letter(p,child,sample,package=='deluxe',details)
    if package=='deluxe':
        draw_certificate(p,children[0],sample)
    p.save();buf.seek(0);return buf

@app.get('/')
def home():
    packages={key:{**value,'available':payments_ready(key)} for key,value in PACKAGES.items()}
    selected=request.args.get('package','basic')
    if selected not in PACKAGES:
        selected='basic'
    return render_template('index.html', packages=packages, selected_package=selected,
                           test_mode=os.environ.get('STRIPE_MODE','test')!='live')

@app.post('/order')
def order():
    package=field('package',12) or 'basic'
    if package not in PACKAGES:
        return 'Please select one of the three Santa packages.',400
    sample=request.form.get('sample')=='yes'
    child=field('child',55);recipient=field('recipient',100);email=field('email',180)
    example=sample and not child
    if sample and not child:
        child='Avery'
    if not sample and (not child or not recipient or '@' not in email or len(email)<5):
        return 'Please enter the child name, purchaser name, and valid email.',400
    first={'child':child,'age':field('age',3),'accomplishment':field('accomplishment',180),'wish':field('wish',120)}
    children=[first]
    if package=='family':
        for number in (2,3):
            name=field('child'+str(number),55)
            if name:
                children.append({'child':name,'age':field('age'+str(number),3),
                                 'accomplishment':field('accomplishment'+str(number),180),
                                 'wish':field('wish'+str(number),120)})
    if example and package=='family' and len(children)==1:
        children.extend([{'child':'Jordan','wish':'a bicycle'},{'child':'Morgan','wish':'a puzzle'}])
    details={'children':children,'example':example}
    if package=='deluxe':
        details.update(activity=field('activity',90) or ('painting animals' if example else ''),
                       message=field('message',140) or ('Keep sharing your wonderful ideas' if example else ''))
    oid=uuid.uuid4().hex;token=secrets.token_urlsafe(32)
    with db() as connection:
        connection.execute(
            'INSERT INTO orders(id,token,child,age,accomplishment,wish,recipient,email,postal_address,created,package,details) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
            (oid,token,child,first['age'],first['accomplishment'],first['wish'],recipient,email,'',
             datetime.now(timezone.utc).isoformat(),package,json.dumps(details)))
    if sample:
        return redirect(url_for('preview',token=token))
    if not payments_ready(package):
        return 'This package checkout is temporarily unavailable. Your sample preview still works.',503
    query=urlencode({'client_reference_id':oid,'prefilled_email':email})
    return redirect(payment_link_url(package)+'?'+query,code=303)

def find_order(token):
    with db() as c:return c.execute('SELECT * FROM orders WHERE token=?',(token,)).fetchone()

def sample_document(order):
    import pymupdf
    return pymupdf.open(stream=pdf_for(order,True).getvalue(),filetype='pdf')

@app.get('/preview/<token>')
def preview(token):
    order=find_order(token)
    if not order:
        abort(404)
    with sample_document(order) as document:
        count=len(document)
    return render_template('preview.html',order=order,package=PACKAGES[order['package']],
                           page_count=count,example=order_details(order).get('example',False),
                           payments=payments_ready(order['package']),
                           test_mode=os.environ.get('STRIPE_MODE','test')!='live')

@app.get('/preview/<token>/page/<int:page>.png')
def preview_image(token,page):
    order=find_order(token)
    if not order:
        abort(404)
    import pymupdf
    with sample_document(order) as document:
        if page<1 or page>len(document):
            abort(404)
        png=document[page-1].get_pixmap(matrix=pymupdf.Matrix(1.4,1.4),alpha=False).tobytes('png')
    return app.response_class(png,mimetype='image/png')

@app.get('/preview/<token>/pdf')
def preview_pdf(token):
    order=find_order(token)
    if not order:
        abort(404)
    return send_file(pdf_for(order,True),mimetype='application/pdf',as_attachment=request.args.get('view') != '1',
                     download_name='Santa_Package_Sample.pdf')

@app.post('/checkout/<token>')
def checkout_preview(token):
    order=find_order(token)
    if not order:
        abort(404)
    if order['paid'] and order['session_id']:
        return redirect(url_for('success',session_id=order['session_id']))
    if order_details(order).get('example'):
        return 'Please personalize the child names on the main page before purchasing.',400
    recipient=field('recipient',100);email=field('email',180)
    if not recipient or '@' not in email or len(email)<5:
        return 'Please enter your name and a valid email to continue to checkout.',400
    if not payments_ready(order['package']):
        return 'Checkout is temporarily unavailable. Your preview is still available.',503
    with db() as connection:
        connection.execute('UPDATE orders SET recipient=?,email=? WHERE id=?',(recipient,email,order['id']))
    query=urlencode({'client_reference_id':order['id'],'prefilled_email':email})
    return redirect(payment_link_url(order['package'])+'?'+query,code=303)

@app.get('/download/<token>')
def download(token):
    o=find_order(token)
    if not o:abort(404)
    if not o['paid']:abort(403)
    return send_file(pdf_for(o),mimetype='application/pdf',as_attachment=request.args.get('view') != '1',download_name=PACKAGES[o['package']]['filename'])

@app.get('/success')
def success():
    sid = request.args.get('session_id', '')
    if not sid.startswith('cs_') or len(sid) > 255:
        abort(400)
    with db() as connection:
        order = connection.execute('SELECT * FROM orders WHERE session_id=?', (sid,)).fetchone()
    # Stripe's signed notification can arrive after the browser redirect.
    paid = bool(order and order['paid'])
    try:
        attempt = max(0, int(request.args.get('retry', '0')))
    except ValueError:
        attempt = 0
    retry_url = url_for('success', session_id=sid, retry=attempt + 1) if not paid and attempt < 20 else None
    return render_template('success.html', paid=paid,
                           link=url_for('download', token=order['token']) if paid else None,
                           retry_url=retry_url, package_name=PACKAGES[order['package']]['name'] if order else '')

@app.post('/stripe-webhook')
def webhook():
    import stripe
    secret = os.environ.get('STRIPE_WEBHOOK_SECRET')
    if not secret:
        return 'Webhook not configured', 503
    try:
        event = stripe.Webhook.construct_event(
            request.get_data(), request.headers.get('Stripe-Signature', ''), secret)
    except (ValueError, stripe.SignatureVerificationError):
        return 'Invalid signature', 400
    handled = {'checkout.session.completed', 'checkout.session.async_payment_succeeded',
               'checkout.session.async_payment_failed'}
    if event['type'] not in handled:
        return jsonify(ok=True)
    session = event['data']['object']
    oid, sid = session.get('client_reference_id'), session.get('id')
    if not oid or not sid or not sid.startswith('cs_'):
        return jsonify(ok=True)
    with db() as connection:
        order = connection.execute('SELECT * FROM orders WHERE id=?',(oid,)).fetchone()
    if not order or order['package'] not in PACKAGES:
        return jsonify(ok=True)
    package=PACKAGES[order['package']]
    expected_link=os.environ.get(package['id_env'],'')
    link=session.get('payment_link')
    if isinstance(link,dict):
        link=link.get('id')
    expected_live=os.environ.get('STRIPE_MODE','test')=='live'
    # The paid package, price, currency, and environment must all match this order.
    if (not expected_link or link!=expected_link
            or session.get('livemode') is not expected_live
            or session.get('mode')!='payment'
            or session.get('currency')!='usd'
            or session.get('amount_total')!=package['price_cents']):
        return jsonify(ok=True)
    paid = (session.get('payment_status') == 'paid'
            and event['type'] != 'checkout.session.async_payment_failed')
    with db() as connection:
        connection.execute(
            'UPDATE orders SET session_id=?, paid=CASE WHEN ? = 1 THEN 1 ELSE paid END '
            'WHERE id=? AND (session_id IS NULL OR session_id=?)',
            (sid, int(paid), oid, sid))
    return jsonify(ok=True)

@app.after_request
def private_responses(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'same-origin'
    return response

@app.get('/health')
def health():return jsonify(status='ok')

if __name__=='__main__':app.run(host='127.0.0.1',port=int(os.environ.get('PORT',5000)),debug=False)

