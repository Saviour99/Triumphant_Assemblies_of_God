"""
Phone numbers collected by the site: the contact form saves (and
normalises) the phone, and Messages > Phone numbers lists every number the
admin may see, with a formula-injection-safe CSV export.

Self-contained: throwaway SQLite file in pytest's tmp_path.
"""
import csv
import io
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Member, ContactMessage
from app.admin_phone_numbers import csv_safe

PASSWORD = 'Secret123!'
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'phones.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    monkeypatch.setattr('app.routes.validate_email', lambda e: True)
    monkeypatch.setattr('app.routes.notify_church', lambda *a, **k: None)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    with application.app_context():
        _db.create_all()
        cache.clear()
        pastor = Admin(username='pastor', email='pastor@church.example.org', role='pastor')
        msgs_only = Admin(username='helper', email='helper@church.example.org', role='admin')
        msgs_only.permissions = json.dumps(['dashboard', 'messages'])
        no_msgs = Admin(username='usher', email='usher@church.example.org', role='admin')
        no_msgs.permissions = json.dumps(['dashboard', 'members'])
        for a in (pastor, msgs_only, no_msgs):
            a.set_password(PASSWORD)
        member = Member(full_name='Kofi Member', email='kofi@example.com', phone='024 555 1234')
        member.set_password('MemberPass123!')
        now = datetime.utcnow()
        _db.session.add_all([
            pastor, msgs_only, no_msgs, member,
            ContactMessage(name='Ama Contact', email='ama@example.com', phone='+233501116130',
                           subject='general', message='Hi', created_at=now - timedelta(days=2)),
            ContactMessage(name='Ama Mensah', email='ama@example.com', phone='+233501116130',
                           subject='visit', message='Again', created_at=now - timedelta(days=1)),
            ContactMessage(name='=HYPERLINK("http://evil")', email='x@example.com', phone='@SUM(1)',
                           subject='general', message='x', created_at=now),
            ContactMessage(name='No Phone', email='np@example.com', phone=None,
                           subject='general', message='x', created_at=now),
        ])
        _db.session.commit()
        yield application
        _db.session.remove()


def _admin(app, email):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': email, 'password': PASSWORD})
    assert r.status_code == 302
    return c


# ---------------------------------------------------------------- capture

def test_contact_js_payload_includes_phone():
    js = (ROOT / 'app/static/js/main.js').read_text()
    body = js[js.index('function initializeContactForm'):]
    body = body[:body.index("fetch('/api/contact-form'")]
    assert re.search(r"phone:\s*document\.getElementById\('contactPhone'\)\.value", body)
    html = (ROOT / 'app/templates/public/contact.html').read_text()
    assert 'id="contactPhone"' in html


@pytest.mark.parametrize('typed, stored', [
    ('050 111 6130', '+233501116130'),
    ('+233 (50) 111-6130', '+233501116130'),
    ('00233501116130', '+233501116130'),
    ('+44 20 7946 0958', '+442079460958'),
])
def test_contact_api_saves_phone(app, typed, stored):
    r = app.test_client().post('/api/contact-form', json={
        'name': 'Yaw', 'email': 'yaw@example.com', 'phone': typed,
        'subject': 'general', 'message': 'Hello, this is my message.',
    })
    assert r.status_code == 201
    m = ContactMessage.query.filter_by(name='Yaw').one()
    assert m.phone == stored
    assert m.phone is None or len(m.phone) <= 20


def test_contact_api_rejects_missing_phone(app):
    """Phone is a required field on the contact form, not optional."""
    r = app.test_client().post('/api/contact-form', json={
        'name': 'Yaw', 'email': 'yaw@example.com', 'phone': '',
        'subject': 'general', 'message': 'Hello, this is my message.',
    })
    assert r.status_code == 400
    assert r.get_json()['field'] == 'phone'
    assert ContactMessage.query.filter_by(name='Yaw').first() is None


@pytest.mark.parametrize('typed', [
    'ext 12',
    'call me on 0501116130 please, after 6pm',
    'not a phone number at all',
])
def test_contact_api_rejects_unparseable_phone(app, typed):
    """A phone that doesn't normalize (app.site_settings.normalize_phone)
    is rejected with a 400, not silently saved as garbage text: same
    standard as phone_number_validator used by admin-side phone fields."""
    r = app.test_client().post('/api/contact-form', json={
        'name': 'Yaw', 'email': 'yaw@example.com', 'phone': typed,
        'subject': 'general', 'message': 'Hello, this is my message.',
    })
    assert r.status_code == 400
    assert r.get_json()['field'] == 'phone'
    assert ContactMessage.query.filter_by(name='Yaw').first() is None


def test_contact_api_rejects_short_message(app):
    r = app.test_client().post('/api/contact-form', json={
        'name': 'Yaw', 'email': 'yaw@example.com', 'phone': '050 111 6130',
        'subject': 'general', 'message': 'too short',
    })
    assert r.status_code == 400
    assert r.get_json()['field'] == 'message'
    assert ContactMessage.query.filter_by(name='Yaw').first() is None


def test_static_urls_are_cache_busted(app):
    html = app.test_client().get('/contact').get_data(as_text=True)
    assert re.search(r'/static/js/main\.js\?v=\d+', html)


# ---------------------------------------------------------------- admin views

def test_messages_list_shows_tel_and_whatsapp_links(app):
    html = _admin(app, 'helper@church.example.org').get('/admin/messages').get_data(as_text=True)
    assert 'href="tel:+233501116130"' in html
    assert 'href="https://wa.me/233501116130"' in html
    assert '+233 50 111 6130' in html
    assert 'Phone numbers' in html  # tab


def test_phone_numbers_view_dedupes_and_shows_member_phones_with_permission(app):
    html = _admin(app, 'pastor@church.example.org').get('/admin/messages/phone-numbers').get_data(as_text=True)
    assert html.count('href="tel:+233501116130"') == 1          # two messages, one row
    assert 'Ama Mensah' in html and 'Ama Contact' not in html   # name from latest contact
    assert 'tel:+233245551234' in html and 'Kofi Member' in html
    assert '>Member<' in html and '>Message<' in html


def test_messages_only_admin_does_not_see_member_phones(app):
    c = _admin(app, 'helper@church.example.org')
    html = c.get('/admin/messages/phone-numbers').get_data(as_text=True)
    assert 'tel:+233501116130' in html
    assert '233245551234' not in html and 'Kofi Member' not in html
    csv_text = c.get('/admin/messages/phone-numbers.csv').get_data(as_text=True)
    assert '233245551234' not in csv_text and 'Kofi Member' not in csv_text


def test_phone_numbers_requires_messages_permission(app):
    c = _admin(app, 'usher@church.example.org')
    assert c.get('/admin/messages/phone-numbers').status_code == 302
    assert c.get('/admin/messages/phone-numbers.csv').status_code == 302
    assert app.test_client().get('/admin/messages/phone-numbers.csv').status_code == 302


def test_phone_numbers_search(app):
    c = _admin(app, 'pastor@church.example.org')
    html = c.get('/admin/messages/phone-numbers?q=0245551234').get_data(as_text=True)
    assert 'Kofi Member' in html and 'Ama Mensah' not in html
    html = c.get('/admin/messages/phone-numbers?q=ama').get_data(as_text=True)
    assert 'Ama Mensah' in html and 'Kofi Member' not in html


def test_phone_numbers_page_has_no_inline_js(app):
    html = _admin(app, 'pastor@church.example.org').get('/admin/messages/phone-numbers').get_data(as_text=True)
    assert not re.search(r'<script\b(?![^>]*\bsrc=)', html, re.I)
    assert not re.search(r'<[a-z][^>]*\son[a-z]+\s*=', html, re.I)


# ---------------------------------------------------------------- CSV

@pytest.mark.parametrize('value, expected', [
    ('=1+1', "'=1+1"), ('+233501116130', "'+233501116130"), ('-2', "'-2"),
    ('@SUM(A1)', "'@SUM(A1)"), ('\t=x', "'\t=x"), ('Ama', 'Ama'), (None, ''),
])
def test_csv_safe(value, expected):
    assert csv_safe(value) == expected


def test_csv_export_headers_and_formula_escaping(app, caplog):
    c = _admin(app, 'pastor@church.example.org')
    with caplog.at_level('INFO'):
        r = c.get('/admin/messages/phone-numbers.csv')
    assert r.status_code == 200
    assert r.mimetype == 'text/csv'
    assert r.headers['Content-Disposition'].startswith('attachment; filename="phone-numbers-')
    assert r.headers['Cache-Control'] == 'no-store'
    rows = list(csv.reader(io.StringIO(r.get_data(as_text=True).lstrip('﻿'))))
    assert rows[0] == ['Phone number', 'Name', 'Sources', 'Last contacted', 'Count']
    cells = [cell for row in rows[1:] for cell in row]
    assert not any(cell[:1] in ('=', '+', '-', '@') for cell in cells)
    assert '\'=HYPERLINK("http://evil")' in cells
    assert "'@SUM(1)" in cells
    ama = next(row for row in rows if row[1] == 'Ama Mensah')
    assert ama[0] == "'+233501116130" and ama[4] == '2'
    assert any('Phone numbers CSV exported by admin' in rec.getMessage() and 'pastor' in rec.getMessage()
               for rec in caplog.records)
