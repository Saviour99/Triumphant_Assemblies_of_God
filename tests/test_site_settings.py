"""
Site settings (/admin/site-settings): developer/pastor-only editing of the
public contact details, service times and social links; values flow to the
footer, contact page and JSON-LD; empty table renders the shipped defaults.
"""
import json
import re

import pytest

from app.models import Admin, SiteSetting, SiteSettingsLog
from app import site_settings as ss

PASSWORD = 'TestPassword123!'
URL = '/admin/site-settings'


def _account(db, role, permissions_all=False):
    a = Admin(username=f'T{role}', email=f'{role}@example.com', role=role)
    a.set_password(PASSWORD)
    if permissions_all:
        from app.models import ADMIN_SECTION_KEYS
        a.set_permissions(ADMIN_SECTION_KEYS)
    db.session.add(a)
    db.session.commit()
    return a


def _login(client, account):
    resp = client.post('/admin/login', data={'email': account.email, 'password': PASSWORD})
    assert resp.status_code in (200, 302)
    return client


def _form_data(**overrides):
    data = {k: v for k, v in ss.DEFAULTS.items() if k != 'service_times'}
    for i, row in enumerate(ss.DEFAULTS['service_times']):
        for f in ('day', 'name', 'start', 'end', 'note'):
            data[f'service_times-{i}-{f}'] = row[f]
    data.update(overrides)
    return data


def _jsonld(html):
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    assert m, 'JSON-LD block missing'
    return json.loads(m.group(1))


@pytest.fixture(autouse=True)
def _clear_cache(app):
    ss.invalidate_cache()
    yield
    ss.invalidate_cache()


def test_empty_table_renders_defaults(client):
    html = client.get('/').get_data(as_text=True)
    assert 'triumphantag@gmail.com' in html
    assert '+233 50 111 6130' in html
    assert 'tel:+233501116130' in html
    assert 'https://wa.me/233501116130' in html
    assert 'Joint Service' in html
    ld = _jsonld(html)
    assert ld['telephone'] == '+233501116130'
    assert ld['email'] == 'triumphantag@gmail.com'
    assert 'Su 07:00-10:30' in ld['openingHours']
    assert 'sameAs' not in ld  # no social links configured by default
    contact = client.get('/contact').get_data(as_text=True)
    assert 'Dansoman' in contact and 'Zuman' not in contact
    assert 'www.facebook.com"' not in contact  # no placeholder social links


@pytest.mark.parametrize('role', ['developer', 'pastor'])
def test_developer_and_pastor_can_edit(client, db, role):
    _login(client, _account(db, role))
    assert client.get(URL).status_code == 200
    resp = client.post(URL, data=_form_data(phone='024 123 4567', social_facebook='https://www.facebook.com/tagaccra'))
    assert resp.status_code == 302
    row = db.session.get(SiteSetting, 'phone')
    assert json.loads(row.setting_value) == '024 123 4567'
    log = SiteSettingsLog.query.one()
    assert 'Phone' in log.changed_fields and 'Facebook' in log.changed_fields
    page = client.get(URL).get_data(as_text=True)
    assert 'Recent changes' in page and f'T{role}' in page


def test_admin_role_forbidden_even_with_all_sections(client, db):
    _login(client, _account(db, 'admin', permissions_all=True))
    assert client.get(URL).status_code == 403
    assert client.post(URL, data=_form_data(phone='024 123 4567')).status_code == 403
    assert SiteSetting.query.count() == 0
    dash = client.get('/admin/dashboard').get_data(as_text=True)
    assert 'site-settings' not in dash


def test_anonymous_redirected_to_login(client):
    resp = client.get(URL)
    assert resp.status_code == 302 and '/admin/login' in resp.headers['Location']


def test_phone_change_appears_everywhere(client, db):
    _login(client, _account(db, 'pastor'))
    client.post(URL, data=_form_data(phone='+233 24 123 4567', whatsapp='0241234567'))
    for path in ('/', '/contact'):
        html = client.get(path).get_data(as_text=True)
        assert '+233 24 123 4567' in html, path
        assert 'tel:+233241234567' in html, path
        assert '+233 50 111 6130' not in html, path
    html = client.get('/').get_data(as_text=True)
    assert _jsonld(html)['telephone'] == '+233241234567'
    assert 'https://wa.me/233241234567' in html


def test_service_times_and_socials_render(client, db):
    _login(client, _account(db, 'developer'))
    data = _form_data(social_youtube='https://www.youtube.com/@tag', social_x='https://x.com/tag')
    data['service_times-0-name'] = 'Sunday Worship'
    data['service_times-0-start'] = '08:00'
    data['service_times-0-end'] = '11:00'
    data['service_times-9-day'] = 'Friday'  # non-contiguous index from an added row
    data['service_times-9-name'] = 'Night Vigil'
    data['service_times-9-start'] = '22:00'
    assert client.post(URL, data=data).status_code == 302
    html = client.get('/').get_data(as_text=True)
    assert 'Sunday Worship, 8:00 – 11:00 AM' in html
    assert 'Night Vigil' in html
    assert 'href="https://www.youtube.com/@tag"' in html
    ld = _jsonld(html)
    assert set(ld['sameAs']) == {'https://www.youtube.com/@tag', 'https://x.com/tag'}
    assert 'Fr 22:00' in ld['openingHours']


@pytest.mark.parametrize('field,value', [
    ('social_facebook', 'https://evil.example.com/facebook.com'),
    ('social_facebook', 'javascript:alert(1)'),
    ('social_instagram', 'ftp://instagram.com/x'),
    ('social_youtube', 'https://youtube.com.evil.net/x'),
    ('email', 'not-an-email'),
    ('phone', '12345'),
    ('phone', '+233 24 123'),
    ('service_times-0-start', '7am'),
    ('service_times-0-end', '06:00'),
    ('founded_year', '94'),
    ('name', 'x' * 151),
])
def test_invalid_values_rejected(client, db, field, value):
    _login(client, _account(db, 'pastor'))
    resp = client.post(URL, data=_form_data(**{field: value}))
    assert resp.status_code == 200
    assert 'Please fix the highlighted fields' in resp.get_data(as_text=True)
    assert SiteSetting.query.count() == 0


def test_values_are_escaped(client, db):
    _login(client, _account(db, 'pastor'))
    client.post(URL, data=_form_data(footer_about='Love & "Purpose" </script><b>x</b>',
                                     tagline='A & B'))
    html = client.get('/').get_data(as_text=True)
    assert '<b>x</b>' not in html
    assert 'Love &amp; &#34;Purpose&#34;' in html
    _jsonld(html)  # still valid JSON


def test_csrf_enforced(app, client, db):
    _login(client, _account(db, 'developer'))
    app.config['WTF_CSRF_ENABLED'] = True
    try:
        resp = client.post(URL, data=_form_data(phone='024 123 4567'))
        assert resp.status_code in (400, 200)
        assert SiteSetting.query.count() == 0
    finally:
        app.config['WTF_CSRF_ENABLED'] = False


def test_db_failure_falls_back_to_defaults(app, monkeypatch):
    def boom():
        raise RuntimeError('db down')
    monkeypatch.setattr(ss, 'load_raw_settings', boom)
    info = ss.get_church_info()
    assert info['email'] == 'triumphantag@gmail.com'


@pytest.mark.parametrize('raw,expected', [
    ('0501116130', '+233501116130'),
    ('050 111 6130', '+233501116130'),
    ('+233 50 111 6130', '+233501116130'),
    ('233501116130', '+233501116130'),
    ('00233501116130', '+233501116130'),
    ('+44 20 7946 0958', '+442079460958'),
    ('12345', None),
    ('+2335011161', None),
])
def test_normalize_phone(raw, expected):
    assert ss.normalize_phone(raw) == expected
