"""
Member SMS features, all built on Vynfy (app/vynfy_client.py):

* app.vynfy_client.send_sms: the generic send wrapper (success, failure,
  not-configured, API-key redaction). No real Vynfy call is ever made:
  every HTTP call is mocked at app.vynfy_client.requests.request.
* Welcome SMS sent on member registration (app/auth.py::register).
* Admin "Bulk SMS" section (app/admin_sms.py): permission-gated,
  compose -> confirm -> send, skips members with no usable phone number.
* `flask sms send-birthdays` CLI command (app/sms_notifications.py):
  finds only today's birthdays and never double-sends on a second run
  the same day.

Self-contained: throwaway SQLite file in pytest's tmp_path, same pattern
as tests/test_phone_numbers.py.
"""
import json
from datetime import date, timedelta
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db
from app import vynfy_client
from app.models import Admin, Member

PASSWORD = 'Secret123!'


def _no_dns(monkeypatch):
    """WTForms Email(check_deliverability=True) would do DNS lookups."""
    import email_validator
    real = email_validator.validate_email
    monkeypatch.setattr(email_validator, 'validate_email',
                        lambda e, **k: real(e, **dict(k, check_deliverability=False)))


@pytest.fixture
def app(tmp_path, monkeypatch):
    _no_dns(monkeypatch)
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'sms.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    # Vynfy "configured" for every test here, purely via app.config (no
    # real key, no real network call (see the module docstring).
    application.config['VYNFY_API_KEY'] = 'vynfy_test_secret_key'
    application.config['VYNFY_BASE_URL'] = 'https://sms.vynfy.test'
    with application.app_context():
        _db.create_all()
        yield application
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def db(app):
    return _db


@pytest.fixture
def client(app):
    return app.test_client()


def _resp(status=200, body=None):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = body if body is not None else {}
    return r


def _dob_for(target, birth_year=1990):
    """A birth date sharing target's month/day (year is irrelevant to the
    birthday check), dodging the Feb-29-on-a-non-leap-birth-year crash."""
    try:
        return date(birth_year, target.month, target.day)
    except ValueError:
        return date(birth_year, 3, 1)


def _login(client, email):
    return client.post('/admin/login', data={'email': email, 'password': PASSWORD})


# ============ vynfy_client.send_sms ============

def test_send_sms_success_returns_parsed_body(app):
    with mock.patch('app.vynfy_client.requests.request',
                     return_value=_resp(200, {'success': True})) as req:
        result = vynfy_client.send_sms('+233501116130', 'Hello there')
    assert result == {'success': True}
    method, url = req.call_args[0]
    assert method == 'POST'
    assert url == 'https://sms.vynfy.test/api/v1/send'
    assert req.call_args.kwargs['json'] == {'phone_number': '+233501116130', 'message': 'Hello there'}
    assert req.call_args.kwargs['headers']['X-API-Key'] == 'vynfy_test_secret_key'


def test_send_sms_http_error_raises_vynfy_error(app):
    with mock.patch('app.vynfy_client.requests.request',
                     return_value=_resp(400, {'message': 'Bad request'})):
        with pytest.raises(vynfy_client.VynfyError):
            vynfy_client.send_sms('+233501116130', 'Hello there')


def test_send_sms_redacts_api_key_from_error_message(app):
    with mock.patch('app.vynfy_client.requests.request',
                     return_value=_resp(400, {'message': 'rejected key vynfy_test_secret_key'})):
        with pytest.raises(vynfy_client.VynfyError) as exc_info:
            vynfy_client.send_sms('+233501116130', 'Hello there')
    assert 'vynfy_test_secret_key' not in exc_info.value.message
    assert '[redacted]' in exc_info.value.message


def test_send_sms_not_configured_without_key(app):
    app.config['VYNFY_API_KEY'] = ''
    with pytest.raises(vynfy_client.VynfyNotConfigured):
        vynfy_client.send_sms('+233501116130', 'Hello there')


def test_send_sms_requires_phone_and_message(app):
    with pytest.raises(vynfy_client.VynfyError):
        vynfy_client.send_sms('', 'Hello there')
    with pytest.raises(vynfy_client.VynfyError):
        vynfy_client.send_sms('+233501116130', '')


# ============ Welcome SMS on registration ============

def test_registration_sends_welcome_sms(app, client, db):
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send:
        resp = client.post('/members/register', data={
            'full_name': 'Ama Mensah',
            'email': 'ama@example.com',
            'phone': '0244123456',
            'password': 'Secret123!',
            'confirm_password': 'Secret123!',
        })
    assert resp.status_code == 302
    member = Member.query.filter_by(email='ama@example.com').first()
    assert member is not None
    mock_send.assert_called_once()
    phone_arg, message_arg = mock_send.call_args[0]
    assert phone_arg == '+233244123456'
    assert 'Triumphant Assemblies of God' in message_arg or 'TAG' in message_arg


def test_registration_succeeds_even_if_welcome_sms_fails(app, client, db):
    with mock.patch('app.sms_notifications.send_sms',
                     side_effect=vynfy_client.VynfyError('simulated failure')):
        resp = client.post('/members/register', data={
            'full_name': 'Kojo Mensah',
            'email': 'kojo@example.com',
            'phone': '0244123457',
            'password': 'Secret123!',
            'confirm_password': 'Secret123!',
        })
    assert resp.status_code == 302
    assert Member.query.filter_by(email='kojo@example.com').first() is not None


def test_registration_rejects_missing_phone(app, client, db):
    """Phone is a required field on the registration form (see
    MemberRegisterForm.phone, app/forms.py): no member row or welcome SMS
    on a submission that leaves it blank."""
    with mock.patch('app.sms_notifications.send_sms') as mock_send:
        resp = client.post('/members/register', data={
            'full_name': 'No Phone',
            'email': 'nophone@example.com',
            'phone': '',
            'password': 'Secret123!',
            'confirm_password': 'Secret123!',
        })
    assert resp.status_code == 200  # re-renders the form with an error, no redirect
    assert Member.query.filter_by(email='nophone@example.com').first() is None
    mock_send.assert_not_called()


# ============ Admin Bulk SMS ============

@pytest.fixture
def admin_with_sms(db):
    admin = Admin(username='smsadmin', email='smsadmin@church.example.org', role='admin')
    admin.set_password(PASSWORD)
    admin.permissions = json.dumps(['dashboard', 'sms_broadcast'])
    db.session.add(admin)
    db.session.commit()
    return admin


@pytest.fixture
def admin_without_sms(db):
    admin = Admin(username='other', email='other@church.example.org', role='admin')
    admin.set_password(PASSWORD)
    admin.permissions = json.dumps(['dashboard', 'members'])
    db.session.add(admin)
    db.session.commit()
    return admin


def test_sms_compose_denied_without_permission(client, admin_without_sms):
    _login(client, admin_without_sms.email)
    resp = client.get('/admin/sms')
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/admin/dashboard')


def test_sms_compose_allowed_with_permission(client, admin_with_sms):
    _login(client, admin_with_sms.email)
    resp = client.get('/admin/sms')
    assert resp.status_code == 200


def test_bulk_sms_compose_confirm_send_skips_bad_numbers(client, admin_with_sms, db):
    members = [
        Member(full_name='Valid One', email='valid1@example.com', phone='0244000001'),
        Member(full_name='Valid Two', email='valid2@example.com', phone='0244000002'),
        Member(full_name='Blank Phone', email='blank@example.com', phone=''),
        Member(full_name='Bad Phone', email='bad@example.com', phone='not-a-number'),
    ]
    for m in members:
        m.set_password(PASSWORD)
    db.session.add_all(members)
    db.session.commit()

    _login(client, admin_with_sms.email)

    # Step 1: compose.
    resp = client.post('/admin/sms', data={'message': 'Service reminder tomorrow 9am'})
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/admin/sms/confirm')

    # Step 2: confirm shows the message + recipient count.
    resp = client.get('/admin/sms/confirm')
    assert resp.status_code == 200
    assert b'Service reminder tomorrow 9am' in resp.data
    assert b'2 member' in resp.data

    # Step 3: send; only the two valid numbers get an SMS.
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send:
        resp = client.post('/admin/sms/send', data={'confirm': 'yes'}, follow_redirects=True)
    assert resp.status_code == 200
    assert mock_send.call_count == 2
    sent_numbers = sorted(call.args[0] for call in mock_send.call_args_list)
    assert sent_numbers == ['+233244000001', '+233244000002']
    assert b'Message sent to 2 member' in resp.data
    assert b'skipped 2' in resp.data


def test_bulk_sms_send_requires_confirmation_checkbox(client, admin_with_sms, db):
    member = Member(full_name='Someone', email='someone@example.com', phone='0244000009')
    member.set_password(PASSWORD)
    db.session.add(member)
    db.session.commit()

    _login(client, admin_with_sms.email)
    client.post('/admin/sms', data={'message': 'Hello everyone'})

    with mock.patch('app.sms_notifications.send_sms') as mock_send:
        resp = client.post('/admin/sms/send', data={}, follow_redirects=True)
    assert resp.status_code == 200
    mock_send.assert_not_called()


# ============ `flask sms send-birthdays` ============

def test_birthday_command_sends_only_to_todays_birthdays(app, db):
    today = date.today()
    not_today = today - timedelta(days=10)

    birthday_member = Member(full_name='Birthday Person', email='birthday@example.com',
                             phone='0244000003', date_of_birth=_dob_for(today))
    other_member = Member(full_name='Someone Else', email='else@example.com',
                          phone='0244000004', date_of_birth=_dob_for(not_today))
    no_dob_member = Member(full_name='No Birthday On File', email='nodob@example.com',
                           phone='0244000005')
    for m in (birthday_member, other_member, no_dob_member):
        m.set_password(PASSWORD)
    db.session.add_all([birthday_member, other_member, no_dob_member])
    db.session.commit()

    runner = app.test_cli_runner()
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send:
        result = runner.invoke(args=['sms', 'send-birthdays'])
    assert result.exit_code == 0, result.output
    assert mock_send.call_count == 1
    assert mock_send.call_args[0][0] == '+233244000003'

    refreshed = db.session.get(Member, birthday_member.id)
    assert refreshed.last_birthday_sms_sent_date == today


def test_birthday_command_does_not_double_send_same_day(app, db):
    today = date.today()
    birthday_member = Member(full_name='Birthday Person', email='birthday2@example.com',
                             phone='0244000006', date_of_birth=_dob_for(today))
    birthday_member.set_password(PASSWORD)
    db.session.add(birthday_member)
    db.session.commit()

    runner = app.test_cli_runner()
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send1:
        runner.invoke(args=['sms', 'send-birthdays'])
    assert mock_send1.call_count == 1

    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send2:
        result2 = runner.invoke(args=['sms', 'send-birthdays'])
    assert result2.exit_code == 0, result2.output
    assert mock_send2.call_count == 0
