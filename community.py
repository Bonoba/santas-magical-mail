"""Members-only friendship, activities and dating, separate from paid work."""
from flask import abort, flash, g, redirect, render_template, request, url_for

KINDS = {'Friendship':'☕', 'Activities':'🎲', 'Dating':'💛'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS community_posts (
 id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
 kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
 location TEXT NOT NULL, schedule TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS community_messages (
 id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES community_posts(id),
 sender_id INTEGER NOT NULL REFERENCES users(id), recipient_id INTEGER NOT NULL REFERENCES users(id),
 body TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS member_blocks (
 owner_id INTEGER NOT NULL REFERENCES users(id), blocked_id INTEGER NOT NULL REFERENCES users(id),
 PRIMARY KEY(owner_id,blocked_id));
CREATE TABLE IF NOT EXISTS community_reports (
 id INTEGER PRIMARY KEY, reporter_id INTEGER NOT NULL REFERENCES users(id),
 post_id INTEGER NOT NULL REFERENCES community_posts(id), reason TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
'''

def register_community(app, db, login_required, field, rate_limit):
    def blocked(a,b):
        return db().execute('SELECT 1 FROM member_blocks WHERE (owner_id=? AND blocked_id=?) OR (owner_id=? AND blocked_id=?)',(a,b,b,a)).fetchone() is not None
    def get_post(post_id):
        post=db().execute('SELECT p.*,u.name FROM community_posts p JOIN users u ON u.id=p.owner_id WHERE p.id=?',(post_id,)).fetchone()
        if not post or blocked(g.user['id'],post['owner_id']):
            abort(404)
        return post
    @app.get('/community')
    @login_required
    def community():
        kind=request.args.get('kind','')
        location=request.args.get('location','').strip()
        sql="""SELECT p.*,u.name FROM community_posts p JOIN users u ON u.id=p.owner_id
          WHERE p.status='open' AND NOT EXISTS (SELECT 1 FROM member_blocks b
          WHERE (b.owner_id=? AND b.blocked_id=p.owner_id) OR (b.blocked_id=? AND b.owner_id=p.owner_id))"""
        params=[g.user['id'],g.user['id']]
        if kind in KINDS:
            sql+=' AND p.kind=?'; params.append(kind)
        if location:
            sql+=' AND p.location LIKE ?'; params.append('%'+location+'%')
        posts=db().execute(sql+' ORDER BY p.id DESC LIMIT 100',params).fetchall()
        return render_template('community.html',posts=posts,kinds=KINDS,kind=kind,location=location)
    @app.route('/community/new',methods=['GET','POST'])
    @login_required
    def community_new():
        if request.method=='POST':
            try:
                kind=field('kind')
                if kind not in KINDS:
                    raise ValueError('Choose friendship, activities or dating.')
                values=(g.user['id'],kind,field('title',5,100),field('body',20,2500),field('location',2,100),field('schedule',2,160))
                rate_limit('community:'+str(g.user['id']),10)
                cur=db().execute('INSERT INTO community_posts(owner_id,kind,title,body,location,schedule) VALUES(?,?,?,?,?,?)',values)
                db().commit()
                flash('Your invitation is posted. Check Community messages for replies.','success')
                return redirect(url_for('community_detail',post_id=cur.lastrowid))
            except ValueError as error:
                flash(str(error),'error')
        return render_template('community_new.html',kinds=KINDS)
    @app.get('/community/<int:post_id>')
    @login_required
    def community_detail(post_id):
        return render_template('community_detail.html',post=get_post(post_id),kinds=KINDS)
    @app.post('/community/<int:post_id>/close')
    @login_required
    def community_close(post_id):
        post=get_post(post_id)
        if post['owner_id']!=g.user['id']:
            abort(403)
        db().execute("UPDATE community_posts SET status='closed' WHERE id=?",(post_id,)); db().commit()
        flash('Your invitation is closed.','success')
        return redirect(url_for('community'))
    @app.post('/community/<int:post_id>/message')
    @login_required
    def community_send(post_id):
        post=get_post(post_id)
        try:
            recipient=int(request.form.get('recipient_id',post['owner_id']))
            if recipient==g.user['id'] or blocked(g.user['id'],recipient):
                abort(403)
            if g.user['id']!=post['owner_id']:
                if recipient!=post['owner_id'] or post['status']!='open':
                    abort(403)
            elif not db().execute('SELECT 1 FROM community_messages WHERE post_id=? AND sender_id=? AND recipient_id=?',
                                (post_id,recipient,g.user['id'])).fetchone():
                abort(403)
            body=field('body',5,2000)
            rate_limit('community-message:'+str(g.user['id']),30)
            db().execute('INSERT INTO community_messages(post_id,sender_id,recipient_id,body) VALUES(?,?,?,?)',
                         (post_id,g.user['id'],recipient,body)); db().commit()
            flash('Your private message was sent.','success')
        except ValueError as error:
            flash(str(error),'error')
        return redirect(url_for('community_inbox'))
    @app.get('/community/messages')
    @login_required
    def community_inbox():
        messages=db().execute('''SELECT m.*,p.title,u.name AS sender_name,r.name AS recipient_name
          FROM community_messages m JOIN community_posts p ON p.id=m.post_id
          JOIN users u ON u.id=m.sender_id JOIN users r ON r.id=m.recipient_id
          WHERE (m.sender_id=? OR m.recipient_id=?) AND NOT EXISTS (SELECT 1 FROM member_blocks b
          WHERE (b.owner_id=? AND b.blocked_id IN(m.sender_id,m.recipient_id))
             OR (b.blocked_id=? AND b.owner_id IN(m.sender_id,m.recipient_id)))
          ORDER BY m.id DESC LIMIT 200''',(g.user['id'],g.user['id'],g.user['id'],g.user['id'])).fetchall()
        blocks=db().execute('SELECT u.id,u.name FROM member_blocks b JOIN users u ON u.id=b.blocked_id WHERE b.owner_id=?',(g.user['id'],)).fetchall()
        return render_template('community_messages.html',messages=messages,blocks=blocks)
    @app.post('/community/<int:post_id>/report')
    @login_required
    def community_report(post_id):
        get_post(post_id)
        try:
            reason=field('reason',10,1000)
            rate_limit('report:'+str(g.user['id']),10)
            db().execute('INSERT INTO community_reports(reporter_id,post_id,reason) VALUES(?,?,?)',(g.user['id'],post_id,reason)); db().commit()
            flash('Report saved for the site operator to review. For immediate danger, contact local emergency services.','info')
        except ValueError as error:
            flash(str(error),'error')
        return redirect(url_for('community'))
    @app.post('/community/block/<int:user_id>')
    @login_required
    def community_block(user_id):
        if user_id==g.user['id'] or not db().execute('SELECT 1 FROM users WHERE id=?',(user_id,)).fetchone():
            abort(400)
        # Only permit blocking someone encountered through a visible post or a conversation.
        encountered=db().execute('SELECT 1 FROM community_posts WHERE owner_id=?',(user_id,)).fetchone() or db().execute('SELECT 1 FROM community_messages WHERE (sender_id=? AND recipient_id=?) OR (recipient_id=? AND sender_id=?)',(g.user['id'],user_id,g.user['id'],user_id)).fetchone()
        if not encountered:
            abort(404)
        if request.form.get('unblock')=='yes':
            db().execute('DELETE FROM member_blocks WHERE owner_id=? AND blocked_id=?',(g.user['id'],user_id))
        elif not db().execute('SELECT 1 FROM member_blocks WHERE owner_id=? AND blocked_id=?',(g.user['id'],user_id)).fetchone():
            db().execute('INSERT INTO member_blocks(owner_id,blocked_id) VALUES(?,?)',(g.user['id'],user_id))
        db().commit(); flash('Your community block list was updated.','success')
        return redirect(url_for('community_inbox'))
