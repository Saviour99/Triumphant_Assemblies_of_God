"""
Dashboard-managed API keys (Admin > Integrations): Paystack keys read at
call time, webhook HMAC with the dashboard key, giving page degrades
without keys, admin alerts for registrations and completed donations
(exactly once), and the Vynfy adapter staying off until a key is saved.

Self-contained SQLite in tmp_path; every HTTP call is mocked. All keys are
fake strings built in the test, never real credentials.
"""
import hashlib
import hmac
import json
import uuid
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app import integrations as integ
from app.models import Admin, Giving, Member, IntegrationSettingLog

ALL_KEYS = list(integ.INTEGRATION_KEYS) + ['INTEGRATIONS_ENCRYPTION_KEY', 'SMTP_HOST', 'SITE_URL']
DASH_SK = 'sk_test_' + 'd' * 40
DASH_PK = 'pk_test_' + 'e' * 40
ENV_SK = 'sk_test_' + 'a' * 40
ENV_PK = 'pk_test_' + 'b' * 40


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'paystack.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    for k in ALL_KEYS:
        monkeypatch.delenv(k, raising=False)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    for k in ALL_KEYS:
        application.config[k] = ''
    application.config['SITE_URL'] = 'https://church.example.org'
    with application.app_context():
        _db.create_all()
        a = Admin(username='dev', email='dev@church.example.org', role='developer')
        a.set_password('Secret123!')
        _db.session.add(a)
        _db.session.commit()
        cache.clear()
        yield application
        _db.session.remove()


@pytest.fixture
def dev(app):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': 'dev@church.example.org', 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _save(client, **fields):
    data = {f: '' for f in ('api_key', 'audience_id', 'mail_from', 'mail_reply_to', 'mail_notify_to',
                            'paystack_secret_key', 'paystack_public_key', 'vynfy_api_key', 'vynfy_base_url')}
    data.update(fields)
    return client.post('/admin/integrations', data=data)


def _donation(amount=100):
    d = Giving(amount=amount, giving_type='tithe', donor_name='Ama Mensah',
               donor_email='ama@example.com', paystack_reference=uuid.uuid4().hex, status='pending')
    _db.session.add(d)
    _db.session.commit()
    return d


def _webhook_body(d):
    return json.dumps({'event': 'charge.success', 'data': {
        'reference': d.paystack_reference, 'status': 'success',
        'amount': int(d.amount * 100), 'currency': 'GHS'}}).encode()


def _sign(key, body):
    return hmac.new(key.encode(), body, hashlib.sha512).hexdigest()


def _verify_resp(d):
    r = mock.Mock()
    r.json.return_value = {'status': True, 'data': {
        'status': 'success', 'amount': int(d.amount * 100), 'currency': 'GHS'}}
    return r


# ------------------------------------------------------- keys + admin page

def test_dashboard_keys_override_env(app, dev):
    app.config['PAYSTACK_SECRET_KEY'] = ENV_SK
    app.config['PAYSTACK_PUBLIC_KEY'] = ENV_PK
    from app import paystack_client
    with app.test_request_context():
        assert paystack_client.secret_key() == ENV_SK
    assert _save(dev, paystack_secret_key=DASH_SK, paystack_public_key=DASH_PK).status_code == 302
    with app.test_request_context():
        assert paystack_client.secret_key() == DASH_SK
        assert paystack_client.public_key() == DASH_PK
    page = dev.get('/admin/integrations').get_data(as_text=True)
    assert DASH_SK not in page and DASH_SK[-4:] in page   # masked only
    assert 'Test mode' in page
    assert 'Payments: Paystack' in page and 'Registration: Vynfy' in page
    # Audit log has key names, never values.
    keys = {r.setting_key for r in IntegrationSettingLog.query.all()}
    assert {'PAYSTACK_SECRET_KEY', 'PAYSTACK_PUBLIC_KEY'} <= keys


def test_invalid_paystack_keys_rejected(app, dev):
    r = _save(dev, paystack_secret_key='pk_test_' + 'x' * 20, paystack_public_key='sk_live_' + 'y' * 20)
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert 'sk_test_' in page and 'pk_test_' in page  # the validation hints
    assert integ.integration_status('PAYSTACK_SECRET_KEY')['source'] == 'unset'


def test_mode_mismatch_warning(app, dev):
    _save(dev, paystack_secret_key='sk_live_' + 'z' * 40, paystack_public_key=DASH_PK)
    page = dev.get('/admin/integrations').get_data(as_text=True)
    assert 'Live mode' in page and 'matching pair' in page


def test_paystack_test_connection_no_key_leak(app, dev):
    _save(dev, paystack_secret_key=DASH_SK)
    ok = mock.Mock(status_code=200)
    ok.json.return_value = {'status': True, 'data': []}
    with mock.patch('app.paystack_client.requests.get', return_value=ok) as get:
        r = dev.post('/admin/integrations/test-paystack', follow_redirects=True)
    assert get.call_args.kwargs['headers']['Authorization'] == f'Bearer {DASH_SK}'
    assert get.call_args.args[0].endswith('/bank')
    body = r.get_data(as_text=True)
    assert 'Connected to Paystack' in body and DASH_SK not in body
    bad = mock.Mock(status_code=401)
    bad.json.return_value = {'status': False, 'message': f'Invalid key {DASH_SK}'}
    with mock.patch('app.paystack_client.requests.get', return_value=bad):
        body = dev.post('/admin/integrations/test-paystack', follow_redirects=True).get_data(as_text=True)
    assert 'rejected' in body and DASH_SK not in body


# ------------------------------------------------------------- giving page

def test_giving_page_degrades_without_keys(app):
    c = app.test_client()
    page = c.get('/giving').get_data(as_text=True)
    assert 'Online giving is being set up' in page
    assert 'id="givingForm"' not in page and 'js.paystack.co' not in page
    r = c.post('/api/giving/init', json={'amount': '10', 'giving_type': 'tithe',
                                         'donor_name': 'A', 'donor_email': 'a@example.com'})
    assert r.status_code == 503


def test_giving_page_uses_dashboard_public_key(app, dev):
    _save(dev, paystack_secret_key=DASH_SK, paystack_public_key=DASH_PK)
    page = app.test_client().get('/giving').get_data(as_text=True)
    assert f'data-paystack-key="{DASH_PK}"' in page
    with mock.patch('app.routes.validate_email', return_value=True):
        r = app.test_client().post('/api/giving/init', json={
            'amount': '10', 'giving_type': 'tithe', 'donor_name': 'Ama', 'donor_email': 'a@example.com'})
    assert r.status_code == 201 and r.get_json()['public_key'] == DASH_PK


# ----------------------------------------------------------------- webhook

def test_webhook_signature_uses_dashboard_key(app, dev):
    app.config['PAYSTACK_SECRET_KEY'] = ENV_SK
    _save(dev, paystack_secret_key=DASH_SK)
    d = _donation()
    body = _webhook_body(d)
    c = app.test_client()
    r = c.post('/api/paystack/webhook', data=body, content_type='application/json',
               headers={'X-Paystack-Signature': _sign(ENV_SK, body)})
    assert r.status_code == 401
    r = c.post('/api/paystack/webhook', data=body, content_type='application/json',
               headers={'X-Paystack-Signature': _sign(DASH_SK, body)})
    assert r.status_code == 200
    assert _db.session.get(Giving, d.id).status == 'completed'


def test_verify_uses_dashboard_key(app, dev):
    _save(dev, paystack_secret_key=DASH_SK, paystack_public_key=DASH_PK)
    d = _donation()
    with mock.patch('app.paystack_client.requests.get', return_value=_verify_resp(d)) as get:
        r = app.test_client().post('/api/paystack/verify', json={'reference': d.paystack_reference})
    assert r.status_code == 200
    assert get.call_args.kwargs['headers']['Authorization'] == f'Bearer {DASH_SK}'


# ------------------------------------------------------------------ alerts

def test_payment_alert_sent_exactly_once(app, dev):
    _save(dev, paystack_secret_key=DASH_SK, paystack_public_key=DASH_PK)
    d = _donation(250)
    body = _webhook_body(d)
    c = app.test_client()
    with mock.patch('app.routes.notify_church') as notify, \
            mock.patch('app.paystack_client.requests.get', return_value=_verify_resp(d)):
        assert c.post('/api/paystack/verify', json={'reference': d.paystack_reference}).status_code == 200
        for _ in range(2):  # webhook + a Paystack retry
            assert c.post('/api/paystack/webhook', data=body, content_type='application/json',
                          headers={'X-Paystack-Signature': _sign(DASH_SK, body)}).status_code == 200
        assert c.post('/api/paystack/verify', json={'reference': d.paystack_reference}).status_code == 200
    assert notify.call_count == 1
    args, kwargs = notify.call_args
    details = dict(args[2])
    assert details['Amount'] == 'GH₵250.00' and details['Fund'] == 'Tithe'
    assert details['Reference'] == d.paystack_reference and details['Donor email'] == 'ama@example.com'
    assert kwargs['cta_url'] == 'https://church.example.org/admin/giving'


def test_payment_alert_webhook_first_then_verify(app, dev):
    _save(dev, paystack_secret_key=DASH_SK, paystack_public_key=DASH_PK)
    d = _donation()
    body = _webhook_body(d)
    c = app.test_client()
    with mock.patch('app.routes.notify_church') as notify, \
            mock.patch('app.paystack_client.requests.get', return_value=_verify_resp(d)):
        c.post('/api/paystack/webhook', data=body, content_type='application/json',
               headers={'X-Paystack-Signature': _sign(DASH_SK, body)})
        c.post('/api/paystack/verify', json={'reference': d.paystack_reference})
    assert notify.call_count == 1


def test_registration_alert_sent_once(app):
    c = app.test_client()
    form = {'full_name': 'Kofi Boateng', 'email': 'kofi@example.com', 'phone': '0244123458',
            'password': 'Str0ng!Passw0rd', 'confirm_password': 'Str0ng!Passw0rd'}
    with mock.patch('app.email_utils.notify_church') as notify, \
            mock.patch('wtforms.validators.Email.__call__', return_value=None):
        r = c.post('/members/register', data=form)
        assert r.status_code == 302, r.get_data(as_text=True)[:500]
        c.post('/members/register', data=form)  # duplicate email: no new member, no alert
    member = Member.query.filter_by(email='kofi@example.com').one()
    assert notify.call_count == 1
    args, kwargs = notify.call_args
    details = dict(args[2])
    assert details['Name'] == 'Kofi Boateng' and details['Email'] == 'kofi@example.com'
    assert kwargs['cta_url'] == f'https://church.example.org/admin/members/{member.id}'


def test_registration_alert_failure_never_breaks_register(app):
    form = {'full_name': 'Esi Owusu', 'email': 'esi@example.com', 'phone': '0241234567',
            'password': 'Str0ng!Passw0rd', 'confirm_password': 'Str0ng!Passw0rd'}
    with mock.patch('app.email_utils.notify_church', side_effect=RuntimeError('boom')), \
            mock.patch('wtforms.validators.Email.__call__', return_value=None):
        r = app.test_client().post('/members/register', data=form)
    assert r.status_code == 302
    assert Member.query.filter_by(email='esi@example.com').count() == 1


# ------------------------------------------------------------------- Vynfy

def test_vynfy_off_until_key_saved(app, dev):
    from app import vynfy_client
    with mock.patch('app.vynfy_client.requests.request') as req:
        with app.test_request_context():
            assert vynfy_client.is_enabled() is False
            with pytest.raises(vynfy_client.VynfyNotConfigured):
                vynfy_client.verify_registration({'phone_number': '+233200000000', 'code': '123456'})
            with pytest.raises(vynfy_client.VynfyNotConfigured):
                vynfy_client.send_registration_otp('+233200000000')
            assert vynfy_client.test_connection()['ok'] is False
        body = dev.post('/admin/integrations/test-vynfy', follow_redirects=True).get_data(as_text=True)
    assert req.call_count == 0  # nothing is ever called while unconfigured
    assert 'Not configured' in body
    page = dev.get('/admin/integrations').get_data(as_text=True)
    assert 'Registration: Vynfy' in page and 'Off (not configured)' in page


def test_vynfy_verify_refuses_unpublished_endpoint(app, dev):
    key = 'vy_' + 'k' * 30
    assert _save(dev, vynfy_api_key=key).status_code == 302
    from app import vynfy_client
    assert vynfy_client.OTP_VERIFY_PATH is None  # not published; never invented
    with mock.patch('app.vynfy_client.requests.request') as req, app.test_request_context():
        assert vynfy_client.is_enabled() is True
        assert vynfy_client.base_url() == vynfy_client.DEFAULT_BASE_URL
        with pytest.raises(vynfy_client.VynfyError):
            vynfy_client.verify_registration({'phone_number': '+233200000000', 'code': '123456'})
    assert req.call_count == 0
    page = dev.get('/admin/integrations').get_data(as_text=True)
    assert key not in page and key[-4:] in page  # masked only


def test_vynfy_otp_send_uses_published_path_and_header(app, dev):
    key = 'vy_' + 'm' * 30
    _save(dev, vynfy_api_key=key)
    from app import vynfy_client
    ok = mock.Mock(status_code=200)
    ok.json.return_value = {'status': 'sent'}
    with mock.patch('app.vynfy_client.requests.request', return_value=ok) as req, app.test_request_context():
        assert vynfy_client.send_registration_otp('+233200000000') == {'status': 'sent'}
    args, kwargs = req.call_args
    assert args[0] == 'POST'
    assert args[1] == 'https://sms.vynfy.com/otp/v1/generate'
    assert kwargs['headers']['X-API-Key'] == key
    assert kwargs['json'] == {'phone_number': '+233200000000'}


def test_vynfy_test_connection_reads_auth_outcome_only(app, dev):
    key = 'vy_' + 'n' * 30
    _save(dev, vynfy_api_key=key)
    from app import vynfy_client
    rejected = mock.Mock(status_code=401)
    rejected.json.return_value = {'error': f'bad key {key}'}
    accepted = mock.Mock(status_code=400)
    accepted.json.return_value = {'error': 'recipients required'}
    with mock.patch('app.vynfy_client.requests.request', return_value=rejected), app.test_request_context():
        res = vynfy_client.test_connection()
    assert res['ok'] is False and key not in res['message']
    with mock.patch('app.vynfy_client.requests.request', return_value=accepted) as req, app.test_request_context():
        res = vynfy_client.test_connection()
    assert res['ok'] is True
    # The probe can never deliver anything: empty body, no recipient.
    assert req.call_args.kwargs['json'] == {}
    body = dev.post('/admin/integrations/test-vynfy', follow_redirects=True)
    assert body.status_code == 200


def test_vynfy_base_url_override_must_be_https(app, dev):
    r = _save(dev, vynfy_base_url='http://insecure.example')
    assert r.status_code == 200 and 'https://' in r.get_data(as_text=True)
    assert integ.integration_status('VYNFY_BASE_URL')['source'] == 'unset'
    assert _save(dev, vynfy_base_url='https://sandbox.vynfy.example').status_code == 302
    from app import vynfy_client
    with app.test_request_context():
        assert vynfy_client.base_url() == 'https://sandbox.vynfy.example'


def test_vynfy_not_wired_into_registration(app):
    """Registration must not call Vynfy yet (owner's fields are pending)."""
    with mock.patch('app.vynfy_client.requests.request') as req, \
            mock.patch('app.email_utils.notify_church'), \
            mock.patch('wtforms.validators.Email.__call__', return_value=None):
        r = app.test_client().post('/members/register', data={
            'full_name': 'Yaw Darko', 'email': 'yaw@example.com', 'phone': '+233200000000',
            'password': 'Str0ng!Passw0rd', 'confirm_password': 'Str0ng!Passw0rd'})
    assert r.status_code == 302
    assert Member.query.filter_by(email='yaw@example.com').count() == 1
    assert req.call_count == 0
