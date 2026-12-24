"""
"Our leadership team" board (About page) + admin CRUD. Self-contained: a
throwaway SQLite file and upload folder in pytest's tmp_path (not the MySQL
test DB). Names below are obvious test fixtures, not real people.
"""
import io
import os

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, LeadershipMember

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64
WEBP = b'RIFF\x00\x00\x00\x00WEBPVP8 ' + b'\x00' * 64


def _make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'lead.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = False
    app.config['MEDIA_COMPRESS_ENABLED'] = False  # fake image bytes; compression is tested elsewhere
    return app


def _add_admin(username, email, role):
    admin = Admin(username=username, email=email, role=role)
    admin.set_password('Secret123!')
    _db.session.add(admin)
    return admin


@pytest.fixture
def lead_app(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        _add_admin('pastor', 'pastor@church.example.org', 'pastor')
        _add_admin('developer', 'developer@church.example.org', 'developer')
        _add_admin('plainadmin', 'plainadmin@church.example.org', 'admin')
        _db.session.commit()
        yield app
        _db.session.remove()


def _login(app, email):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': email, 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _add(client, name='Test Person One', role_pill='Test Role', title='Test Title',
        order='1', photo=None, filename='p.png', published=True, bio='A **bold** bio.',
        tags='Tag One\nTag Two', scripture_text=None, scripture_citation=None,
        contact_email=None):
    data = {
        'full_name': name, 'role_pill': role_pill, 'title': title,
        'display_order': order, 'bio': bio, 'tags': tags,
    }
    if scripture_text:
        data['scripture_text'] = scripture_text
    if scripture_citation:
        data['scripture_citation'] = scripture_citation
    if contact_email:
        data['contact_email'] = contact_email
    if published:
        data['is_published'] = 'y'
    if photo is not None:
        data['photo'] = (io.BytesIO(photo), filename)
    return client.post('/admin/leadership/add', data=data,
                       content_type='multipart/form-data', follow_redirects=False)


def _photo_abs(app, rel):
    return os.path.join(app.config['UPLOAD_FOLDER'], rel[len('uploads/'):])


# ============ CRUD ============

def test_add_edit_delete_with_photo(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    assert c.get('/admin/leadership').status_code == 200
    assert c.get('/admin/leadership/add').status_code == 200

    r = _add(c, photo=PNG, scripture_text='Quote text', scripture_citation='John 3:16',
             contact_email='leader@church.example.org')
    assert r.status_code == 302
    member = LeadershipMember.query.one()
    assert member.full_name == 'Test Person One' and member.role_pill == 'Test Role'
    assert member.title == 'Test Title'
    assert member.tag_list == ['Tag One', 'Tag Two']
    assert member.scripture_citation == 'John 3:16'
    assert member.contact_email == 'leader@church.example.org'
    assert member.is_published is True
    assert member.photo_filename.startswith('uploads/leadership/') and member.photo_filename.endswith('.png')
    first_photo = _photo_abs(lead_app, member.photo_filename)
    assert os.path.exists(first_photo)

    # Edit: rename + replace the photo; the old file is removed.
    r = c.post(f'/admin/leadership/{member.id}/edit', data={
        'full_name': 'Test Person Renamed', 'role_pill': 'Other Role', 'title': 'Other Title',
        'display_order': '5', 'bio': 'Updated bio.',
        'photo': (io.BytesIO(JPEG), 'new.jpg'),
    }, content_type='multipart/form-data')
    assert r.status_code == 302
    _db.session.expire_all()
    member = _db.session.get(LeadershipMember, member.id)
    assert member.full_name == 'Test Person Renamed' and member.display_order == 5
    assert member.is_published is False  # unticked
    assert member.photo_filename.endswith('.jpg')
    assert not os.path.exists(first_photo)
    second_photo = _photo_abs(lead_app, member.photo_filename)
    assert os.path.exists(second_photo)

    # Remove photo -> monogram.
    c.post(f'/admin/leadership/{member.id}/edit', data={
        'full_name': 'Test Person Renamed', 'role_pill': 'Other Role', 'title': 'Other Title',
        'display_order': '5', 'bio': 'Updated bio.',
        'remove_photo': 'y', 'is_published': 'y',
    }, content_type='multipart/form-data')
    _db.session.expire_all()
    member = _db.session.get(LeadershipMember, member.id)
    assert member.photo_filename is None
    assert not os.path.exists(second_photo)

    # Delete is POST-only and removes the single row.
    assert c.get(f'/admin/leadership/{member.id}/delete').status_code == 405
    assert c.post(f'/admin/leadership/{member.id}/delete').status_code == 302
    assert LeadershipMember.query.count() == 0


def test_delete_removes_photo_file(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    _add(c, photo=WEBP, filename='x.webp')
    member = LeadershipMember.query.one()
    path = _photo_abs(lead_app, member.photo_filename)
    assert os.path.exists(path)
    c.post(f'/admin/leadership/{member.id}/delete')
    assert not os.path.exists(path)


def test_required_fields(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    r = _add(c, name='', role_pill='', title='', bio='')
    assert r.status_code == 200
    assert LeadershipMember.query.count() == 0


def test_move_up_down(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    for name in ('Test A', 'Test B', 'Test C'):
        _add(c, name=name, order='0')  # equal orders: id breaks the tie
    ids = [m.id for m in LeadershipMember.query.order_by(LeadershipMember.id).all()]
    c.post(f'/admin/leadership/{ids[2]}/move/up')
    _db.session.expire_all()
    order = [m.full_name for m in LeadershipMember.query.order_by(LeadershipMember.display_order).all()]
    assert order == ['Test A', 'Test C', 'Test B']


# ============ File validation ============

def test_rejects_non_image_bytes(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    r = _add(c, photo=b'<?php echo 1; ?>' + b'\x00' * 40, filename='evil.png')
    assert r.status_code == 200
    assert b'does not look like' in r.data
    assert LeadershipMember.query.count() == 0


def test_stored_filename_is_random(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    _add(c, photo=PNG, filename='../../etc/My Photo.png')
    member = LeadershipMember.query.one()
    name = member.photo_filename.rsplit('/', 1)[-1]
    assert member.photo_filename.startswith('uploads/leadership/')
    assert 'etc' not in name and 'Photo' not in name and len(name) == 32 + 4


# ============ Permissions: developer + pastor only, never 'admin' ============

def test_plain_admin_is_forbidden_even_if_authenticated(lead_app):
    c = _login(lead_app, 'plainadmin@church.example.org')
    assert c.get('/admin/leadership').status_code == 403
    assert c.get('/admin/leadership/add').status_code == 403
    r = c.post('/admin/leadership/add', data={'full_name': 'Test X'})
    assert r.status_code == 403
    assert LeadershipMember.query.count() == 0
    dash = c.get('/admin/dashboard').get_data(as_text=True)
    assert 'leadership' not in dash.lower()  # no sidebar link


def test_developer_and_pastor_allowed(lead_app):
    for email in ('developer@church.example.org', 'pastor@church.example.org'):
        c = _login(lead_app, email)
        r = c.get('/admin/leadership')
        assert r.status_code == 200
        assert b'Add leader' in r.data


def test_anonymous_redirected_to_login(lead_app):
    c = lead_app.test_client()
    r = c.get('/admin/leadership')
    assert r.status_code == 302 and '/admin/login' in r.headers['Location']


def test_leadership_is_not_a_grantable_section():
    from app.models import ADMIN_SECTION_KEYS
    assert 'leadership' not in ADMIN_SECTION_KEYS


# ============ Public About page ============

def test_about_hides_section_when_empty(lead_app):
    r = lead_app.test_client().get('/about')
    assert r.status_code == 200
    assert b'Our leadership team' not in r.data


def test_about_shows_published_only_in_order_with_bold_and_scripture(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    _add(c, name='Test Second', role_pill='Role Two', title='Title Two', order='2')
    _add(c, name='Test First', role_pill='Role One', title='Title One', order='1', photo=PNG,
         bio='Hello **world** today.', scripture_text='A quote', scripture_citation='Psalm 1')
    _add(c, name='Test Hidden', role_pill='Role Hidden', title='Title Hidden', order='0',
         published=False)
    page = lead_app.test_client().get('/about').data
    assert b'Our leadership team' in page
    assert b'Test Hidden' not in page
    assert page.index(b'Test First') < page.index(b'Test Second')
    assert b'uploads/leadership/' in page
    assert b'<strong>world</strong>' in page
    assert b'A quote' in page and b'Psalm 1' in page
    assert b'>TS<' in page  # monogram for the no-photo entry (Test Second)


def test_public_cache_invalidated_on_change(lead_app):
    c = _login(lead_app, 'pastor@church.example.org')
    public = lead_app.test_client()
    assert b'Our leadership team' not in public.get('/about').data  # primes the cache (empty)
    _add(c, name='Test Cached', role_pill='Role', title='Title')
    assert b'Test Cached' in public.get('/about').data
    member = LeadershipMember.query.one()
    c.post(f'/admin/leadership/{member.id}/delete')
    assert b'Our leadership team' not in public.get('/about').data
