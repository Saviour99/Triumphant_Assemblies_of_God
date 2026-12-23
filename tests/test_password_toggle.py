"""
Lightweight markup checks for the password show/hide toggle (owner
request: "add hide/show on every password field, login + register on
the main site, and the same on the admin section") and the name/email/
phone placeholders added alongside it. These don't execute JS -- they
just assert the required markup (a `data-password-toggle` button with
a matching `data-target`, plus its icon) is present on each touched
page, and that the shared script (app/static/js/password_toggle.js) is
actually loaded. The no-inline-JS requirement itself is already covered
by tests/test_csp.py, which renders these same pages.
"""
import pytest

from app.models import Admin

DEV_PASSWORD = 'DevPass123!'


def _assert_toggle_for(html, field_id):
    assert f'data-target="{field_id}"' in html, f'no password toggle targeting #{field_id}'
    assert 'data-password-toggle' in html
    assert 'fa-eye' in html


PUBLIC_TOGGLE_PAGES = [
    ('/members/login', ['password']),
    ('/members/register', ['password', 'confirm_password']),
]


@pytest.mark.parametrize('path,fields', PUBLIC_TOGGLE_PAGES)
def test_public_password_fields_have_toggle(client, path, fields):
    html = client.get(path).get_data(as_text=True)
    assert 'js/password_toggle.js' in html
    for field_id in fields:
        _assert_toggle_for(html, field_id)


def test_register_has_name_email_phone_placeholders(client):
    html = client.get('/members/register').get_data(as_text=True)
    assert 'placeholder="Enter your full name"' in html
    assert 'placeholder="you@example.com"' in html
    assert 'placeholder="+233 20 000 0000"' in html


def test_login_has_email_placeholder(client):
    html = client.get('/members/login').get_data(as_text=True)
    assert 'placeholder="you@example.com"' in html


def test_admin_login_has_password_toggle(client):
    html = client.get('/admin/login').get_data(as_text=True)
    assert 'js/password_toggle.js' in html
    _assert_toggle_for(html, 'password')


def test_admin_account_add_has_toggle_and_placeholders(db, client):
    dev = Admin(username='Dev', email='dev-toggle-test@example.com', role='developer')
    dev.set_password(DEV_PASSWORD)
    db.session.add(dev)
    db.session.commit()
    client.post('/admin/login', data={'email': dev.email, 'password': DEV_PASSWORD})

    html = client.get('/admin/accounts/add').get_data(as_text=True)
    assert 'js/password_toggle.js' in html
    _assert_toggle_for(html, 'newPasswordField')
    _assert_toggle_for(html, 'confirmPasswordField')
    assert 'placeholder="e.g. Ama Mensah"' in html
    assert 'placeholder="you@example.com"' in html
