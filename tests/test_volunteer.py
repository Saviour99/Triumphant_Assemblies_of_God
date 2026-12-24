"""
Volunteer signups: public /volunteer page + /api/volunteer-form submission,
and the admin triage inbox (People > Volunteer applications,
app/admin_volunteers.py). Self-contained: a throwaway SQLite file in
pytest's tmp_path, same pattern as tests/test_ministries.py /
tests/test_married_couples.py (not the MySQL test DB).
"""
import json
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Ministry, VolunteerApplication

PASSWORD = 'Secret123!'


@pytest.fixture(autouse=True)
def _skip_email_deliverability_check():
    """validate_email() does a real MX/A DNS lookup (app/utils.py); fine
    in production, a flaky/offline dependency in a test run. Keep syntax
    checking (so 'not-an-email' still fails) but drop check_deliverability,
    same workaround as tests/test_ebook_purchases.py's
    mock.patch('app.routes.validate_email', ...)."""
    from email_validator import validate_email as _real_validate_email, EmailNotValidError

    def _lenient(email):
        if not email:
            return False
        try:
            _real_validate_email(email, check_deliverability=False)
            return True
        except EmailNotValidError:
            return False

    with mock.patch('app.routes.validate_email', side_effect=_lenient):
        yield


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'volunteer.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    with application.app_context():
        _db.create_all()
        cache.clear()
        yield application
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def db(app):
    return _db


@pytest.fixture
def client(app):
    return app.test_client()


def _add_admin(username, email, role, permissions=None):
    admin = Admin(username=username, email=email, role=role)
    admin.set_password(PASSWORD)
    if permissions is not None:
        admin.permissions = json.dumps(permissions)
    _db.session.add(admin)
    return admin


def _login(client, email):
    return client.post('/admin/login', data={'email': email, 'password': PASSWORD})


def _add_ministry(db, name='Youth Ministry', slug='youth-ministry'):
    m = Ministry(name=name, slug=slug, short_description='Short desc', is_published=True)
    db.session.add(m)
    db.session.commit()
    return m


FORM_DATA = {
    'full_name': 'Kofi Mensah',
    'email': 'kofi@example.com',
    'phone': '0244000010',
    'ministry': 'other',
    'availability_note': 'Weekday evenings',
    'message': 'I would love to help with sound.',
}


# ============ Public page ============

def test_volunteer_page_loads(client):
    r = client.get('/volunteer')
    assert r.status_code == 200
    assert b'volunteerForm' in r.data


def test_volunteer_page_lists_published_ministries_in_dropdown(client, db):
    m = _add_ministry(db)
    hidden = Ministry(name='Hidden Ministry', slug='hidden-ministry', short_description='x', is_published=False)
    db.session.add(hidden)
    db.session.commit()
    page = client.get('/volunteer').data
    assert f'<option value="{m.slug}">{m.name}</option>'.encode() in page
    assert b'Hidden Ministry' not in page
    assert b'Other / not sure yet' in page


def test_ministry_detail_links_to_volunteer_with_preselect(client, db):
    m = _add_ministry(db)
    r = client.get(f'/ministries/{m.slug}')
    assert r.status_code == 200
    assert f'/volunteer?ministry={m.slug}'.encode() in r.data


def test_ministries_listing_links_to_volunteer_page(client, db):
    r = client.get('/ministries')
    assert r.status_code == 200
    assert b'href="/volunteer"' in r.data


# ============ Public submission ============

def test_submit_creates_row_with_ministry_linked(client, db):
    m = _add_ministry(db)
    data = dict(FORM_DATA, ministry=m.slug)
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 201
    assert r.get_json()['success'] is True
    app_row = VolunteerApplication.query.one()
    assert app_row.full_name == 'Kofi Mensah'
    assert app_row.email == 'kofi@example.com'
    assert app_row.ministry_id == m.id
    assert app_row.ministry.slug == m.slug
    assert app_row.status == 'new'
    assert app_row.availability_note == 'Weekday evenings'


def test_submit_with_other_ministry_leaves_ministry_id_null(client, db):
    data = dict(FORM_DATA, ministry='other')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 201
    app_row = VolunteerApplication.query.one()
    assert app_row.ministry_id is None


def test_submit_with_unknown_ministry_slug_leaves_ministry_id_null(client, db):
    data = dict(FORM_DATA, ministry='does-not-exist')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 201
    app_row = VolunteerApplication.query.one()
    assert app_row.ministry_id is None


def test_submit_rejects_missing_name(client, db):
    data = dict(FORM_DATA, full_name='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert 'required' in r.get_json()['message'].lower()
    assert VolunteerApplication.query.count() == 0


def test_submit_rejects_missing_email(client, db):
    data = dict(FORM_DATA, email='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert VolunteerApplication.query.count() == 0


def test_submit_rejects_invalid_email(client, db):
    data = dict(FORM_DATA, email='not-an-email')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert 'valid' in r.get_json()['message'].lower()
    assert VolunteerApplication.query.count() == 0


def test_submit_message_can_be_blank(client, db):
    """'message' ("anything else you'd like us to know") is the only
    genuinely optional field on this form: phone, ministry and
    availability_note are all required (see the tests below)."""
    data = dict(FORM_DATA, message='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 201
    app_row = VolunteerApplication.query.one()
    assert app_row.message is None


def test_submit_rejects_missing_phone(client, db):
    data = dict(FORM_DATA, phone='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert r.get_json()['field'] == 'phone'
    assert VolunteerApplication.query.count() == 0


def test_submit_rejects_missing_ministry(client, db):
    data = dict(FORM_DATA, ministry='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert r.get_json()['field'] == 'ministry'
    assert VolunteerApplication.query.count() == 0


def test_submit_rejects_missing_availability(client, db):
    data = dict(FORM_DATA, availability_note='')
    r = client.post('/api/volunteer-form', data=json.dumps(data), content_type='application/json')
    assert r.status_code == 400
    assert r.get_json()['field'] == 'availability_note'
    assert VolunteerApplication.query.count() == 0


# ============ Admin: permissions ============

@pytest.fixture
def perms_app(db):
    _add_admin('pastor', 'pastor@church.example.org', 'pastor')
    _add_admin('limited', 'limited@church.example.org', 'admin', ['dashboard'])
    _add_admin('granted', 'granted@church.example.org', 'admin', ['volunteer_applications'])
    _add_admin('legacy', 'legacy@church.example.org', 'admin')  # NULL = full access
    db.session.commit()


def test_denied_without_permission(client, perms_app):
    _login(client, 'limited@church.example.org')
    resp = client.get('/admin/volunteer-applications')
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/admin/dashboard')
    assert b'/admin/volunteer-applications' not in client.get('/admin/dashboard').data


def test_allowed_with_granted_permission(client, perms_app):
    _login(client, 'granted@church.example.org')
    assert client.get('/admin/volunteer-applications').status_code == 200


def test_allowed_for_legacy_null_permissions(client, perms_app):
    _login(client, 'legacy@church.example.org')
    assert client.get('/admin/volunteer-applications').status_code == 200


def test_allowed_for_pastor(client, perms_app):
    _login(client, 'pastor@church.example.org')
    assert client.get('/admin/volunteer-applications').status_code == 200


def test_anonymous_redirected_to_login(client, perms_app):
    r = client.get('/admin/volunteer-applications')
    assert r.status_code == 302 and '/admin/login' in r.headers['Location']


def test_section_key_registered():
    from app.models import ADMIN_SECTION_KEYS, ADMIN_SECTION_GROUPS
    assert 'volunteer_applications' in ADMIN_SECTION_KEYS
    people = dict(ADMIN_SECTION_GROUPS)['People']
    assert ('volunteer_applications', 'Volunteer applications') in people


# ============ Admin: list + status + delete ============

def test_admin_list_shows_submission_with_ministry_name(client, perms_app, db):
    m = _add_ministry(db)
    client.post('/api/volunteer-form',
               data=json.dumps(dict(FORM_DATA, ministry=m.slug)), content_type='application/json')
    _login(client, 'pastor@church.example.org')
    page = client.get('/admin/volunteer-applications').data
    assert b'Kofi Mensah' in page
    assert m.name.encode() in page


def test_status_filter_and_transitions_persist(client, perms_app, db):
    client.post('/api/volunteer-form', data=json.dumps(FORM_DATA), content_type='application/json')
    row = VolunteerApplication.query.one()
    c = client
    _login(c, 'pastor@church.example.org')

    # Starts "new"
    assert c.get('/admin/volunteer-applications?status=new').status_code == 200
    page = c.get('/admin/volunteer-applications?status=archived').data
    assert b'Kofi Mensah' not in page

    r = c.post(f'/admin/volunteer-applications/{row.id}/contacted', data={'back_status': ''})
    assert r.status_code == 302
    _db.session.expire_all()
    assert _db.session.get(VolunteerApplication, row.id).status == 'contacted'

    r = c.post(f'/admin/volunteer-applications/{row.id}/archive', data={'back_status': ''})
    assert r.status_code == 302
    _db.session.expire_all()
    assert _db.session.get(VolunteerApplication, row.id).status == 'archived'

    r = c.post(f'/admin/volunteer-applications/{row.id}/reopen', data={'back_status': ''})
    assert r.status_code == 302
    _db.session.expire_all()
    assert _db.session.get(VolunteerApplication, row.id).status == 'new'


def test_admin_delete_removes_row(client, perms_app, db):
    client.post('/api/volunteer-form', data=json.dumps(FORM_DATA), content_type='application/json')
    row = VolunteerApplication.query.one()
    _login(client, 'pastor@church.example.org')
    assert client.get(f'/admin/volunteer-applications/{row.id}/delete').status_code == 405
    r = client.post(f'/admin/volunteer-applications/{row.id}/delete')
    assert r.status_code == 302
    assert VolunteerApplication.query.count() == 0


def test_deleting_ministry_sets_application_ministry_null(client, perms_app, db):
    m = _add_ministry(db)
    client.post('/api/volunteer-form',
               data=json.dumps(dict(FORM_DATA, ministry=m.slug)), content_type='application/json')
    row = VolunteerApplication.query.one()
    assert row.ministry_id == m.id

    _login(client, 'pastor@church.example.org')
    client.post(f'/admin/ministries/{m.id}/delete')

    _db.session.expire_all()
    refreshed = _db.session.get(VolunteerApplication, row.id)
    assert refreshed is not None
    assert refreshed.ministry_id is None
