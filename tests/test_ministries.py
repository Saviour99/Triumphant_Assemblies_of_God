"""
Church ministries (public /ministries listing + /ministries/<slug> "know
more" pages) + admin CRUD. Self-contained: a throwaway SQLite file and
upload folder in pytest's tmp_path (not the MySQL test DB), same pattern
as tests/test_executives.py.
"""
import io
import json
import os

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Ministry

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64
JPEG = b'\xff\xd8\xff\xe0' + b'\x00' * 64


def _make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'min.db'}")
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
def min_app(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        _add_admin('pastor', 'pastor@church.example.org', 'pastor')
        _add_admin('limited', 'limited@church.example.org', 'admin', ['dashboard'])
        _add_admin('granted', 'granted@church.example.org', 'admin', ['ministries'])
        _add_admin('legacy', 'legacy@church.example.org', 'admin')  # NULL = full access
        _db.session.commit()
        yield app
        _db.session.remove()


def _login(app, email):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': email, 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _add(client, name='Test Ministry One', short='A short test description.', order='1',
         slug=None, detail=None, icon=None, image=None, filename='p.png', published=True):
    data = {'name': name, 'short_description': short, 'display_order': order}
    if slug is not None:
        data['slug'] = slug
    if detail is not None:
        data['detail_content'] = detail
    if icon is not None:
        data['icon'] = icon
    if published:
        data['is_published'] = 'y'
    if image is not None:
        data['image'] = (io.BytesIO(image), filename)
    return client.post('/admin/ministries/add', data=data,
                       content_type='multipart/form-data', follow_redirects=False)


def _image_abs(app, rel):
    return os.path.join(app.config['UPLOAD_FOLDER'], rel[len('uploads/'):])


# ============ CRUD ============

def test_add_edit_delete_with_image(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    assert c.get('/admin/ministries').status_code == 200
    assert c.get('/admin/ministries/add').status_code == 200

    r = _add(c, image=PNG)
    assert r.status_code == 302
    m = Ministry.query.one()
    assert m.name == 'Test Ministry One'
    assert m.short_description == 'A short test description.'
    assert m.is_published is True
    assert m.slug == 'test-ministry-one'
    assert m.image_filename.startswith('uploads/ministries/') and m.image_filename.endswith('.png')
    first_image = _image_abs(min_app, m.image_filename)
    assert os.path.exists(first_image)

    # Edit: rename + replace the image; the old file is removed.
    r = c.post(f'/admin/ministries/{m.id}/edit', data={
        'name': 'Test Ministry Renamed', 'short_description': 'Updated description.',
        'display_order': '5', 'image': (io.BytesIO(JPEG), 'new.jpg'),
    }, content_type='multipart/form-data')
    assert r.status_code == 302
    _db.session.expire_all()
    m = _db.session.get(Ministry, m.id)
    assert m.name == 'Test Ministry Renamed' and m.display_order == 5
    assert m.is_published is False  # unticked
    assert m.image_filename.endswith('.jpg')
    assert not os.path.exists(first_image)
    second_image = _image_abs(min_app, m.image_filename)
    assert os.path.exists(second_image)
    # Slug is unchanged by a rename (left blank on edit -> keeps its own slug).
    assert m.slug == 'test-ministry-one'

    # Remove image.
    c.post(f'/admin/ministries/{m.id}/edit', data={
        'name': 'Test Ministry Renamed', 'short_description': 'Updated description.',
        'display_order': '5', 'remove_image': 'y', 'is_published': 'y',
    }, content_type='multipart/form-data')
    _db.session.expire_all()
    m = _db.session.get(Ministry, m.id)
    assert m.image_filename is None
    assert not os.path.exists(second_image)

    # Delete is POST-only and removes the single row.
    assert c.get(f'/admin/ministries/{m.id}/delete').status_code == 405
    assert c.post(f'/admin/ministries/{m.id}/delete').status_code == 302
    assert Ministry.query.count() == 0


def test_delete_removes_image_file(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, image=PNG, filename='x.png')
    m = Ministry.query.one()
    path = _image_abs(min_app, m.image_filename)
    assert os.path.exists(path)
    c.post(f'/admin/ministries/{m.id}/delete')
    assert not os.path.exists(path)


def test_required_fields(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    r = _add(c, name='', short='')
    assert r.status_code == 200
    assert Ministry.query.count() == 0


def test_move_up_down(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    for name in ('Test A', 'Test B', 'Test C'):
        _add(c, name=name, order='0')  # equal orders: id breaks the tie
    ids = [m.id for m in Ministry.query.order_by(Ministry.id).all()]
    c.post(f'/admin/ministries/{ids[2]}/move/up')
    _db.session.expire_all()
    order = [m.name for m in Ministry.query.order_by(Ministry.display_order).all()]
    assert order == ['Test A', 'Test C', 'Test B']


# ============ Slug behaviour ============

def test_slug_auto_generated_from_name(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name="Children's Ministry")
    m = Ministry.query.one()
    assert m.slug == 'childrens-ministry'


def test_slug_explicit_is_slugified(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Test Ministry', slug='My Custom Slug!!')
    m = Ministry.query.one()
    assert m.slug == 'my-custom-slug'


def test_slug_collision_gets_suffixed(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Youth Ministry')
    _add(c, name='Youth Ministry')
    slugs = sorted(m.slug for m in Ministry.query.all())
    assert slugs == ['youth-ministry', 'youth-ministry-2']


# ============ File validation ============

def test_rejects_non_image_bytes(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    r = _add(c, image=b'<?php echo 1; ?>' + b'\x00' * 40, filename='evil.png')
    assert r.status_code == 200
    assert b'does not look like' in r.data
    assert Ministry.query.count() == 0


def test_rejects_oversize(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    r = _add(c, image=PNG + b'\x00' * (2 * 1024 * 1024 + 10))
    assert r.status_code in (200, 413)
    assert Ministry.query.count() == 0


# ============ Permissions ============

def test_admin_without_section_is_denied(min_app):
    c = _login(min_app, 'limited@church.example.org')
    for url in ('/admin/ministries', '/admin/ministries/add'):
        r = c.get(url)
        assert r.status_code == 302 and '/admin/dashboard' in r.headers['Location']
    r = c.post('/admin/ministries/add', data={'name': 'Test X', 'short_description': 'Y'})
    assert r.status_code == 302
    assert Ministry.query.count() == 0
    assert b'/admin/ministries' not in c.get('/admin/dashboard').data  # no sidebar link


def test_granted_and_legacy_admins_allowed(min_app):
    for email in ('granted@church.example.org', 'legacy@church.example.org'):
        c = _login(min_app, email)
        r = c.get('/admin/ministries')
        assert r.status_code == 200
        assert b'Add ministry' in r.data


def test_anonymous_redirected_to_login(min_app):
    c = min_app.test_client()
    r = c.get('/admin/ministries')
    assert r.status_code == 302 and '/admin/login' in r.headers['Location']


def test_section_key_registered():
    from app.models import ADMIN_SECTION_KEYS, ADMIN_SECTION_GROUPS
    assert 'ministries' in ADMIN_SECTION_KEYS
    content = dict(ADMIN_SECTION_GROUPS)['Content']
    assert ('ministries', 'Ministries') in content


# ============ Public pages ============

def test_public_listing_shows_published_only_in_order(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Test Second', short='Second desc', order='2')
    _add(c, name='Test First', short='First desc', order='1')
    _add(c, name='Test Hidden', short='Hidden desc', order='0', published=False)
    page = min_app.test_client().get('/ministries').data
    assert b'Test Hidden' not in page
    assert page.index(b'Test First') < page.index(b'Test Second')
    assert b'Know more about Test First' in page


def test_public_cache_invalidated_on_change(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    public = min_app.test_client()
    assert b'Test Cached' not in public.get('/ministries').data  # primes the cache (empty)
    _add(c, name='Test Cached', short='Cached desc')
    assert b'Test Cached' in public.get('/ministries').data
    m = Ministry.query.one()
    c.post(f'/admin/ministries/{m.id}/delete')
    assert b'Test Cached' not in public.get('/ministries').data


def test_detail_page_renders_for_published_ministry(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Test Detail Ministry', short='Short desc',
         detail='Paragraph one.\n\nParagraph two.')
    m = Ministry.query.one()
    r = min_app.test_client().get(f'/ministries/{m.slug}')
    assert r.status_code == 200
    assert b'Test Detail Ministry' in r.data
    assert b'Paragraph one.' in r.data and b'Paragraph two.' in r.data
    assert f'/contact?subject={m.slug}'.encode() in r.data


def test_detail_page_404s_for_unpublished_or_unknown_slug(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Test Unpublished', short='Short desc', published=False)
    client = min_app.test_client()
    m = Ministry.query.one()
    assert client.get(f'/ministries/{m.slug}').status_code == 404
    assert client.get('/ministries/does-not-exist').status_code == 404


def test_contact_page_lists_published_ministries_as_subjects(min_app):
    c = _login(min_app, 'pastor@church.example.org')
    _add(c, name='Test Subject Ministry', short='Short desc')
    _add(c, name='Test Hidden Ministry', short='Short desc', published=False)
    m = Ministry.query.filter_by(name='Test Subject Ministry').one()
    page = min_app.test_client().get('/contact').data
    assert f'<option value="{m.slug}">Test Subject Ministry Enquiry</option>'.encode() in page
    assert b'Test Hidden Ministry' not in page
