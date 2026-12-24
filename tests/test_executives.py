"""
Church executives (About page profiles) + admin CRUD. Self-contained: a
throwaway SQLite file and upload folder in pytest's tmp_path (not the MySQL
test DB). Names below are obvious test fixtures, not real people.
"""
import io
import json
import os

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, ChurchExecutive

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
WEBP = b'RIFF\x00\x00\x00\x00WEBPVP8 ' + b'\x00' * 64


def _make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'ex.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = False
    app.config['MEDIA_COMPRESS_ENABLED'] = False  # fake image bytes; compression is tested elsewhere
    return app


def _add_admin(username, email, role, permissions=None):
    admin = Admin(username=username, email=email, role=role)
    admin.set_password('Secret123!')
    if permissions is not None:
        admin.permissions = json.dumps(permissions)
    _db.session.add(admin)
    return admin


@pytest.fixture
def ex_app(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        _add_admin('pastor', 'pastor@church.example.org', 'pastor')
        _add_admin('limited', 'limited@church.example.org', 'admin', ['dashboard'])
        _add_admin('granted', 'granted@church.example.org', 'admin', ['executives'])
        _add_admin('legacy', 'legacy@church.example.org', 'admin')  # NULL = full access
        _db.session.commit()
        yield app
        _db.session.remove()


def _login(app, email):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': email, 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _add(client, name='Test Person One', role='Test Role', order='1', photo=None,
         filename='p.png', published=True):
    data = {'full_name': name, 'role_title': role, 'display_order': order}
    if published:
        data['is_published'] = 'y'
    if photo is not None:
        data['photo'] = (io.BytesIO(photo), filename)
    return client.post('/admin/executives/add', data=data,
                       content_type='multipart/form-data', follow_redirects=False)


def _photo_abs(app, rel):
    return os.path.join(app.config['UPLOAD_FOLDER'], rel[len('uploads/'):])


# ============ CRUD ============

def test_add_edit_delete_with_photo(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    assert c.get('/admin/executives').status_code == 200
    assert c.get('/admin/executives/add').status_code == 200

    r = _add(c, photo=PNG)
    assert r.status_code == 302
    ex = ChurchExecutive.query.one()
    assert ex.full_name == 'Test Person One' and ex.role_title == 'Test Role'
    assert ex.is_published is True
    assert ex.photo_filename.startswith('uploads/executives/') and ex.photo_filename.endswith('.png')
    first_photo = _photo_abs(ex_app, ex.photo_filename)
    assert os.path.exists(first_photo)

    # Edit: rename + replace the photo; the old file is removed.
    r = c.post(f'/admin/executives/{ex.id}/edit', data={
        'full_name': 'Test Person Renamed', 'role_title': 'Other Role', 'display_order': '5',
        'photo': (io.BytesIO(JPEG), 'new.jpg'),
    }, content_type='multipart/form-data')
    assert r.status_code == 302
    _db.session.expire_all()
    ex = _db.session.get(ChurchExecutive, ex.id)
    assert ex.full_name == 'Test Person Renamed' and ex.display_order == 5
    assert ex.is_published is False  # unticked
    assert ex.photo_filename.endswith('.jpg')
    assert not os.path.exists(first_photo)
    second_photo = _photo_abs(ex_app, ex.photo_filename)
    assert os.path.exists(second_photo)

    # Remove photo -> monogram.
    c.post(f'/admin/executives/{ex.id}/edit', data={
        'full_name': 'Test Person Renamed', 'role_title': 'Other Role', 'display_order': '5',
        'remove_photo': 'y', 'is_published': 'y',
    }, content_type='multipart/form-data')
    _db.session.expire_all()
    ex = _db.session.get(ChurchExecutive, ex.id)
    assert ex.photo_filename is None
    assert not os.path.exists(second_photo)

    # Delete is POST-only and removes the single row.
    assert c.get(f'/admin/executives/{ex.id}/delete').status_code == 405
    assert c.post(f'/admin/executives/{ex.id}/delete').status_code == 302
    assert ChurchExecutive.query.count() == 0


def test_delete_removes_photo_file(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    _add(c, photo=WEBP, filename='x.webp')
    ex = ChurchExecutive.query.one()
    path = _photo_abs(ex_app, ex.photo_filename)
    assert os.path.exists(path)
    c.post(f'/admin/executives/{ex.id}/delete')
    assert not os.path.exists(path)


def test_required_fields(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    r = _add(c, name='', role='')
    assert r.status_code == 200
    assert ChurchExecutive.query.count() == 0


def test_move_up_down(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    for name in ('Test A', 'Test B', 'Test C'):
        _add(c, name=name, order='0')  # equal orders: id breaks the tie
    ids = [e.id for e in ChurchExecutive.query.order_by(ChurchExecutive.id).all()]
    c.post(f'/admin/executives/{ids[2]}/move/up')
    _db.session.expire_all()
    order = [e.full_name for e in ChurchExecutive.query.order_by(ChurchExecutive.display_order).all()]
    assert order == ['Test A', 'Test C', 'Test B']
    c.post(f'/admin/executives/{ids[0]}/move/up')  # already first: no change
    c.post(f'/admin/executives/{ids[0]}/move/down')
    _db.session.expire_all()
    order = [e.full_name for e in ChurchExecutive.query.order_by(ChurchExecutive.display_order).all()]
    assert order == ['Test C', 'Test A', 'Test B']


# ============ File validation ============

def test_rejects_non_image_bytes(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    r = _add(c, photo=b'<?php echo 1; ?>' + b'\x00' * 40, filename='evil.png')
    assert r.status_code == 200
    assert b'does not look like' in r.data
    assert ChurchExecutive.query.count() == 0
    folder = os.path.join(ex_app.config['UPLOAD_FOLDER'], 'executives')
    assert not os.path.isdir(folder) or not os.listdir(folder)


def test_rejects_wrong_extension(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    r = _add(c, photo=PNG, filename='photo.gif')
    assert r.status_code == 200
    assert ChurchExecutive.query.count() == 0


def test_rejects_oversize(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    r = _add(c, photo=PNG + b'\x00' * (3 * 1024 * 1024 + 10))
    assert r.status_code in (200, 413)
    assert ChurchExecutive.query.count() == 0


def test_stored_filename_is_random(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    _add(c, photo=PNG, filename='../../etc/My Photo.png')
    ex = ChurchExecutive.query.one()
    name = ex.photo_filename.rsplit('/', 1)[-1]
    assert ex.photo_filename.startswith('uploads/executives/')
    assert 'etc' not in name and 'Photo' not in name and len(name) == 32 + 4


# ============ Permissions ============

def test_admin_without_section_is_denied(ex_app):
    c = _login(ex_app, 'limited@church.example.org')
    for url in ('/admin/executives', '/admin/executives/add'):
        r = c.get(url)
        assert r.status_code == 302 and '/admin/dashboard' in r.headers['Location']
    r = c.post('/admin/executives/add', data={'full_name': 'Test X', 'role_title': 'Y'})
    assert r.status_code == 302
    assert ChurchExecutive.query.count() == 0
    assert b'/admin/executives' not in c.get('/admin/dashboard').data  # no sidebar link


def test_granted_and_legacy_admins_allowed(ex_app):
    for email in ('granted@church.example.org', 'legacy@church.example.org'):
        c = _login(ex_app, email)
        r = c.get('/admin/executives')
        assert r.status_code == 200
        assert b'Add executive' in r.data


def test_anonymous_redirected_to_login(ex_app):
    c = ex_app.test_client()
    r = c.get('/admin/executives')
    assert r.status_code == 302 and '/admin/login' in r.headers['Location']


def test_section_key_registered():
    from app.models import ADMIN_SECTION_KEYS, ADMIN_SECTION_GROUPS
    assert 'executives' in ADMIN_SECTION_KEYS
    content = dict(ADMIN_SECTION_GROUPS)['Content']
    assert ('executives', 'Executives') in content


# ============ Public About page ============

def test_about_hides_section_when_empty(ex_app):
    r = ex_app.test_client().get('/about')
    assert r.status_code == 200
    assert b'Church executives' not in r.data
    assert b'executives.css' not in r.data
    # Leadership team is its own data-driven section (tests/test_leadership.py)
    # and is likewise hidden when no member rows exist.
    assert b'Our leadership team' not in r.data


def test_about_shows_published_only_in_order(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    _add(c, name='Test Second', role='Role Two', order='2')
    _add(c, name='Test First', role='Role One', order='1', photo=PNG)
    _add(c, name='Test Hidden', role='Role Hidden', order='0', published=False)
    page = ex_app.test_client().get('/about').data
    assert b'Church executives' in page
    assert b'Test Hidden' not in page
    assert page.index(b'Test First') < page.index(b'Test Second')
    assert b'uploads/executives/' in page
    assert b'>TS<' in page  # monogram for the no-photo entry


def test_public_cache_invalidated_on_change(ex_app):
    c = _login(ex_app, 'pastor@church.example.org')
    public = ex_app.test_client()
    assert b'Church executives' not in public.get('/about').data  # primes the cache (empty)
    _add(c, name='Test Cached', role='Role')
    assert b'Test Cached' in public.get('/about').data
    ex = ChurchExecutive.query.one()
    c.post(f'/admin/executives/{ex.id}/delete')
    assert b'Church executives' not in public.get('/about').data
