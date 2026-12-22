"""
Testimony submissions + moderation. Self-contained: a throwaway SQLite file
and upload folder in pytest's tmp_path (not the MySQL test DB).
"""
import io
import os

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Member, Testimony

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
TEXT = 'God provided for my family when we had nothing left, and I want everyone to know His faithfulness.'


def _make_app(tmp_path, monkeypatch, csrf=False, ratelimit=False):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'tm.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', csrf)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', ratelimit, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = ratelimit
    return app


@pytest.fixture
def tm_app(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        admin = Admin(username='pastor', email='pastor@church.example.org', role='pastor')
        admin.set_password('Secret123!')
        member = Member(full_name='Ama Mensah', email='ama@example.com')
        member.set_password('MemberPass123!')
        _db.session.add_all([admin, member])
        _db.session.commit()
        yield app
        _db.session.remove()


def _member_client(app):
    c = app.test_client()
    r = c.post('/members/login', data={'email': 'ama@example.com', 'password': 'MemberPass123!'})
    assert r.status_code == 302
    return c


def _admin_client(app):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': 'pastor@church.example.org', 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _submit(client, photo=PNG, filename='me.png', text=TEXT, consent='y'):
    data = {'testimony': text}
    if consent:
        data['consent'] = consent
    if photo is not None:
        data['photo'] = (io.BytesIO(photo), filename)
    return client.post('/blog/testimonies/share', data=data, content_type='multipart/form-data')


def test_member_submits_with_photo_goes_pending_not_public(tm_app):
    c = _member_client(tm_app)
    r = _submit(c)
    assert r.status_code == 302 and r.headers['Location'].endswith('/blog/testimonies#share')

    t = Testimony.query.one()
    assert t.status == 'pending'
    assert t.member_id is not None and t.name == 'Ama Mensah'
    assert t.image_filename.startswith('uploads/testimonies/') and t.image_filename.endswith('.png')
    assert os.path.exists(os.path.join(tm_app.config['UPLOAD_FOLDER'], 'testimonies',
                                       os.path.basename(t.image_filename)))

    page = c.get('/blog/testimonies').get_data(as_text=True)
    assert 'pastoral team will review it' in page
    assert TEXT[:40] not in page
    assert TEXT[:40] not in c.get('/blog').get_data(as_text=True)
    # Member sees it on their profile with its status.
    prof = c.get('/members/profile').get_data(as_text=True)
    assert 'Waiting for review' in prof


def test_admin_approves_then_public_and_reject_hides(tm_app):
    _submit(_member_client(tm_app))
    t = Testimony.query.one()
    admin = _admin_client(tm_app)

    listing = admin.get('/admin/testimonies?status=pending').get_data(as_text=True)
    assert 'Ama Mensah' in listing and 'Approve' in listing

    r = admin.post(f'/admin/testimonies/{t.id}/approve')
    assert r.status_code == 302
    _db.session.refresh(t)
    assert t.status == 'approved' and t.reviewed_by_admin_id is not None and t.reviewed_at

    public = tm_app.test_client()
    assert TEXT[:40] in public.get('/blog/testimonies').get_data(as_text=True)
    blog = public.get('/blog').get_data(as_text=True)
    assert TEXT[:40] in blog and t.image_filename in blog

    admin.post(f'/admin/testimonies/{t.id}/reject')
    _db.session.refresh(t)
    assert t.status == 'rejected'
    assert TEXT[:40] not in public.get('/blog/testimonies').get_data(as_text=True)


def test_non_image_upload_rejected(tm_app):
    c = _member_client(tm_app)
    _submit(c, photo=b'%PDF-1.4 not a photo', filename='evil.png')
    _submit(c, photo=b'MZ\x90\x00binary', filename='evil.exe')
    assert Testimony.query.count() == 0
    folder = os.path.join(tm_app.config['UPLOAD_FOLDER'], 'testimonies')
    assert not os.path.isdir(folder) or os.listdir(folder) == []


def test_validation_requires_consent_and_length(tm_app):
    c = _member_client(tm_app)
    _submit(c, photo=None, consent=None)
    _submit(c, photo=None, text='Too short')
    assert Testimony.query.count() == 0
    _submit(c, photo=None)
    assert Testimony.query.one().image_filename is None


def test_anonymous_post_blocked(tm_app):
    c = tm_app.test_client()
    r = _submit(c)
    assert r.status_code == 302 and '/members/login' in r.headers['Location']
    assert Testimony.query.count() == 0
    page = c.get('/blog/testimonies').get_data(as_text=True)
    assert 'Sign in to share your testimony' in page


def test_admin_cannot_submit_as_member(tm_app):
    r = _submit(_admin_client(tm_app))
    assert r.status_code == 403
    assert Testimony.query.count() == 0


def test_delete_removes_photo_file(tm_app):
    _submit(_member_client(tm_app))
    t = Testimony.query.one()
    path = os.path.join(tm_app.config['UPLOAD_FOLDER'], 'testimonies', os.path.basename(t.image_filename))
    assert os.path.exists(path)
    _admin_client(tm_app).post(f'/admin/testimonies/{t.id}/delete')
    assert Testimony.query.count() == 0
    assert not os.path.exists(path)


def test_admin_add_with_photo_then_remove(tm_app):
    admin = _admin_client(tm_app)
    r = admin.post('/admin/testimonies/add', data={
        'name': 'Kojo Antwi', 'testimony': TEXT, 'photo': (io.BytesIO(PNG), 'k.png'),
    }, content_type='multipart/form-data')
    assert r.status_code == 302
    t = Testimony.query.one()
    assert t.status == 'approved' and t.image_filename
    path = os.path.join(tm_app.config['UPLOAD_FOLDER'], 'testimonies', os.path.basename(t.image_filename))
    admin.post(f'/admin/testimonies/{t.id}/edit', data={
        'name': 'Kojo Antwi', 'testimony': TEXT, 'remove_photo': 'y',
    }, content_type='multipart/form-data')
    _db.session.refresh(t)
    assert t.image_filename is None and not os.path.exists(path)
    # No photo -> initials monogram on the public card.
    assert 'tm-card__mono' in tm_app.test_client().get('/blog/testimonies').get_data(as_text=True)


def test_anonymous_cannot_moderate(tm_app):
    _submit(_member_client(tm_app))
    t = Testimony.query.one()
    r = tm_app.test_client().post(f'/admin/testimonies/{t.id}/approve')
    assert r.status_code in (302, 403)  # login redirect or blocked outright
    if r.status_code == 302:
        assert '/admin/login' in r.headers['Location']
    r = _member_client(tm_app).post(f'/admin/testimonies/{t.id}/approve')
    assert r.status_code == 403
    _db.session.refresh(t)
    assert t.status == 'pending'


def test_csrf_enforced(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch, csrf=True)
    with app.app_context():
        _db.create_all()
        member = Member(full_name='Ama Mensah', email='ama@example.com')
        member.set_password('MemberPass123!')
        _db.session.add(member)
        _db.session.commit()
        c = app.test_client()
        # Log in by session instead of the (CSRF-protected) login form.
        with c.session_transaction() as s:
            s['_user_id'] = member.get_id()
            s['_fresh'] = True
        r = _submit(c, photo=None)
        assert r.status_code in (400, 302)
        assert Testimony.query.count() == 0
        _db.session.remove()


def test_rate_limited_per_member(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch, ratelimit=True)
    with app.app_context():
        _db.create_all()
        member = Member(full_name='Ama Mensah', email='ama@example.com')
        member.set_password('MemberPass123!')
        _db.session.add(member)
        _db.session.commit()
        c = _member_client(app)
        codes = [_submit(c, photo=None).status_code for _ in range(4)]
        assert codes[:3] == [302, 302, 302] and codes[3] == 429
        assert Testimony.query.count() == 3
        _db.session.remove()
