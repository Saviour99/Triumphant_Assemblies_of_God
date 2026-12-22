"""
Content-Security-Policy: script-src must not allow 'unsafe-inline', and no
rendered page may depend on it, i.e. no inline <script> without src (other
than non-executed JSON-LD), no on*="..." event-handler attributes and no
javascript: URLs. Inline behaviour lives in app/static/js/*.js instead.
"""
import re

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Member

DEV_PASSWORD = 'DevPass123!'
MEMBER_PASSWORD = 'MemberPass123!'

PUBLIC_PAGES = [
    '/', '/about', '/sermons', '/events', '/blog', '/blog/testimonies',
    '/blog/search?q=faith', '/contact', '/giving', '/giving/thank-you',
    '/members/login', '/members/register', '/members/forgot-password',
    '/admin/login', '/admin/forgot-password',
]
ADMIN_PAGES = [
    '/admin/dashboard', '/admin/members', '/admin/members/add',
    '/admin/accounts', '/admin/accounts/add', '/admin/accounts/{other_id}/edit',
    '/admin/site-settings', '/admin/integrations', '/admin/newsletter/compose',
    '/admin/testimonies', '/admin/testimonies/add', '/admin/events',
    '/admin/devotions/add', '/admin/sermons/video', '/admin/giving',
    '/admin/live-stream', '/admin/login-history', '/admin/profile',
]

INLINE_SCRIPT = re.compile(r'<script\b(?![^>]*\bsrc=)([^>]*)>', re.I)
EVENT_ATTR = re.compile(r'<[a-z][^>]*\son[a-z]+\s*=', re.I)


@pytest.fixture
def csp_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'csp.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['RATELIMIT_ENABLED'] = False
    with app.app_context():
        _db.create_all()
        cache.clear()
        dev = Admin(username='dev', email='dev@church.example.org', role='developer')
        dev.set_password(DEV_PASSWORD)
        other = Admin(username='helper', email='helper@church.example.org', role='admin')
        other.set_password(DEV_PASSWORD)
        member = Member(full_name='Ama Mensah', email='ama@example.com')
        member.set_password(MEMBER_PASSWORD)
        _db.session.add_all([dev, other, member])
        _db.session.commit()
        app.config['_CSP_OTHER_ID'] = other.id
        yield app
        _db.session.remove()


def _script_src(resp):
    csp = resp.headers.get('Content-Security-Policy', '')
    for directive in csp.split(';'):
        parts = directive.split()
        if parts and parts[0] == 'script-src':
            return parts[1:]
    raise AssertionError(f'no script-src in CSP: {csp!r}')


def _assert_no_inline_js(path, html):
    for m in INLINE_SCRIPT.finditer(html):
        assert 'application/ld+json' in m.group(1), f'{path}: inline <script{m.group(1)}>'
    bad = EVENT_ATTR.search(html)
    assert not bad, f'{path}: inline event handler {bad.group(0)[:120]!r}'
    assert 'javascript:' not in html.lower(), f'{path}: javascript: URL'


def _check(client, path):
    resp = client.get(path)
    assert resp.status_code == 200, f'{path} -> {resp.status_code}'
    src = _script_src(resp)
    assert "'unsafe-inline'" not in src and "'unsafe-eval'" not in src, f'{path}: {src}'
    assert "'self'" in src
    _assert_no_inline_js(path, resp.get_data(as_text=True))


def test_csp_header_script_src_has_no_unsafe_inline(csp_app):
    resp = csp_app.test_client().get('/')
    src = _script_src(resp)
    assert "'unsafe-inline'" not in src
    for origin in ('cdn.jsdelivr.net', 'cdnjs.cloudflare.com', 'js.paystack.co',
                   'www.youtube.com', 's.ytimg.com'):
        assert origin in src


@pytest.mark.parametrize('path', PUBLIC_PAGES)
def test_public_pages_have_no_inline_js(csp_app, path):
    _check(csp_app.test_client(), path)


def test_member_profile_has_no_inline_js(csp_app):
    c = csp_app.test_client()
    r = c.post('/members/login', data={'email': 'ama@example.com', 'password': MEMBER_PASSWORD})
    assert r.status_code == 302
    _check(c, '/members/profile')


def test_admin_pages_have_no_inline_js(csp_app):
    c = csp_app.test_client()
    r = c.post('/admin/login', data={'email': 'dev@church.example.org', 'password': DEV_PASSWORD})
    assert r.status_code == 302
    other_id = csp_app.config['_CSP_OTHER_ID']
    for path in ADMIN_PAGES:
        _check(c, path.format(other_id=other_id))


def test_moved_scripts_are_loaded(csp_app):
    c = csp_app.test_client()
    c.post('/admin/login', data={'email': 'dev@church.example.org', 'password': DEV_PASSWORD})
    other_id = csp_app.config['_CSP_OTHER_ID']
    for path in ('/admin/accounts/add', f'/admin/accounts/{other_id}/edit'):
        html = c.get(path).get_data(as_text=True)
        assert 'js/admin_permissions.js' in html and 'js/admin_accounts.js' in html
        assert 'data-perm-grid' in html and 'data-generate-password' in html
    html = c.get('/admin/site-settings').get_data(as_text=True)
    assert 'js/admin_site_settings.js' in html and 'id="serviceRowTemplate"' in html
