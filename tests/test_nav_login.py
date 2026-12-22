"""
Public nav: Membership and Login are merged into a single Login item.

- Anonymous visitors see one "Login" nav link and no separate "Members" link.
- A successful member login lands on the Membership page (auth.profile),
  unless a safe same-site `next` is given; unsafe `next` values are ignored.
- A signed-in member's nav shows "Membership" plus the POST logout form.
"""
import re

import pytest

from app.models import Member

PASSWORD = 'MemberPass123!'


@pytest.fixture
def member(db):
    m = Member(full_name='Ama Mensah', email='ama@example.com')
    m.set_password(PASSWORD)
    db.session.add(m)
    db.session.commit()
    return m


def _main_nav(html):
    match = re.search(r'<nav class="navbar.*?</nav>', html, re.S)
    assert match, 'main navbar not found'
    return match.group(0)


def _login(client, next_url=None):
    url = '/members/login'
    if next_url is not None:
        url += '?next=' + next_url
    return client.post(url, data={'email': 'ama@example.com', 'password': PASSWORD})


def test_anonymous_nav_has_single_login_item(client):
    nav = _main_nav(client.get('/').get_data(as_text=True))
    assert re.search(r'href="/members/login"[^>]*>Login</a>', nav)
    assert '>Members</a>' not in nav
    assert '/members/register' not in nav
    assert '>Membership</a>' not in nav
    assert 'action="/members/logout"' not in nav


def test_login_redirects_to_membership_page(client, member):
    resp = _login(client)
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/members/profile')
    page = client.get('/members/profile')
    assert page.status_code == 200


def test_login_honours_safe_next(client, member):
    resp = _login(client, '/events')
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/events')


@pytest.mark.parametrize('bad', [
    'https://evil.example/', '//evil.example/', '/\\evil.example', 'javascript:alert(1)',
])
def test_login_ignores_unsafe_next(client, member, bad):
    resp = _login(client, bad)
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/members/profile')
    assert 'evil.example' not in resp.headers['Location']


def test_logged_in_nav_shows_membership_and_logout(client, member):
    _login(client)
    nav = _main_nav(client.get('/').get_data(as_text=True))
    assert re.search(r'href="/members/profile"[^>]*>Membership</a>', nav)
    assert re.search(r'<form method="post" action="/members/logout"', nav)
    assert 'name="csrf_token"' in nav
    assert '>Login</a>' not in nav
    assert '>Members</a>' not in nav


def test_register_route_still_exists(client):
    assert client.get('/members/register').status_code == 200
