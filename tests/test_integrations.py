"""
Admin -> Integrations (developer-only email provider settings) and the
app/integrations.py getter. Self-contained SQLite in tmp_path; every Resend
HTTP call is mocked.
"""
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app import integrations as integ
from app.models import Admin, IntegrationSetting, IntegrationSettingLog

KEYS = list(integ.INTEGRATION_KEYS)
FAKE_KEY = 're_test_ABCDEFGHIJ1234'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'integ.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    for k in KEYS + ['INTEGRATIONS_ENCRYPTION_KEY']:
        monkeypatch.delenv(k, raising=False)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    for k in KEYS + ['INTEGRATIONS_ENCRYPTION_KEY']:
        application.config[k] = ''
    with application.app_context():
        _db.create_all()
        for role in ('developer', 'pastor', 'admin'):
            a = Admin(username=role, email=f'{role}@church.example.org', role=role)
            a.set_password('Secret123!')
            _db.session.add(a)
        _db.session.commit()
        cache.clear()
        yield application
        _db.session.remove()


def _login(app, role):
    c = app.test_client()
    r = c.post('/admin/login', data={'email': f'{role}@church.example.org', 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


@pytest.fixture
def dev(app):
    return _login(app, 'developer')


def _save(client, **fields):
    data = {'api_key': '', 'audience_id': '', 'mail_from': '', 'mail_reply_to': '', 'mail_notify_to': ''}
    data.update(fields)
    return client.post('/admin/integrations', data=data)


def test_developer_can_view_page_no_store(dev):
    r = dev.get('/admin/integrations')
    assert r.status_code == 200
    assert 'no-store' in r.headers['Cache-Control']
    assert b'Not set' in r.data


@pytest.mark.parametrize('role', ['pastor', 'admin'])
def test_pastor_and_admin_forbidden(app, role):
    c = _login(app, role)
    assert c.get('/admin/integrations').status_code == 403
    assert c.post('/admin/integrations', data={}).status_code == 403
    assert c.post('/admin/integrations/remove', data={'key': 'RESEND_API_KEY'}).status_code == 403
    assert c.post('/admin/integrations/test').status_code == 403


def test_save_masks_and_encrypts(app, dev):
    r = _save(dev, api_key=FAKE_KEY, mail_from='Church <no-reply@church.example.org>')
    assert r.status_code == 302
    row = IntegrationSetting.query.filter_by(setting_key='RESEND_API_KEY').one()
    assert row.is_secret
    assert row.value_encrypted and FAKE_KEY not in row.value_encrypted
    from_row = IntegrationSetting.query.filter_by(setting_key='MAIL_FROM').one()
    assert 'no-reply@church.example.org' not in from_row.value_encrypted
    assert integ.get_integration('RESEND_API_KEY') == FAKE_KEY

    page = dev.get('/admin/integrations').data.decode()
    assert FAKE_KEY not in page
    assert 're_••••1234' in page
    assert 'Saved' in page
    # Audit: key names logged, never values.
    logs = IntegrationSettingLog.query.all()
    assert {l.setting_key for l in logs} == {'RESEND_API_KEY', 'MAIL_FROM'}
    assert all(l.action == 'saved' for l in logs)


def test_blank_api_key_keeps_current(app, dev):
    _save(dev, api_key=FAKE_KEY)
    _save(dev, api_key='', audience_id='aud_123')
    assert integ.get_integration('RESEND_API_KEY') == FAKE_KEY
    assert integ.get_integration('RESEND_AUDIENCE_ID') == 'aud_123'


def test_remove_saved_key(app, dev):
    _save(dev, api_key=FAKE_KEY)
    r = dev.post('/admin/integrations/remove', data={'key': 'RESEND_API_KEY'})
    assert r.status_code == 302
    assert IntegrationSetting.query.filter_by(setting_key='RESEND_API_KEY').first() is None
    assert integ.get_integration('RESEND_API_KEY') is None
    assert IntegrationSettingLog.query.filter_by(action='removed').count() == 1


def test_invalid_inputs_rejected(app, dev):
    r = _save(dev, api_key='not-a-key', mail_from='bad address')
    assert r.status_code == 200
    assert IntegrationSetting.query.count() == 0
    r = _save(dev, mail_from='no-reply@church.example.org', mail_notify_to='Office <x@y.org>')
    assert r.status_code == 200  # notify inbox must be a plain email
    assert IntegrationSetting.query.count() == 0


def test_csrf_required(app):
    app.config['WTF_CSRF_ENABLED'] = True
    c = app.test_client()  # log in via the session directly (login form needs CSRF too)
    with c.session_transaction() as s:
        dev_admin = Admin.query.filter_by(role='developer').one()
        s['_user_id'] = dev_admin.get_id()
        s['_fresh'] = True
    r = c.post('/admin/integrations', data={'api_key': FAKE_KEY})
    assert r.status_code in (400, 200)
    assert IntegrationSetting.query.count() == 0


def test_precedence_admin_over_env_over_default(app, dev, monkeypatch):
    assert integ.get_integration('MAIL_FROM', 'dflt@example.org') == 'dflt@example.org'
    app.config['MAIL_FROM'] = 'env@example.org'
    assert integ.get_integration('MAIL_FROM', 'dflt@example.org') == 'env@example.org'
    _save(dev, mail_from='admin@example.org')
    assert integ.get_integration('MAIL_FROM', 'dflt@example.org') == 'admin@example.org'
    page = dev.get('/admin/integrations').data.decode()
    assert 'Saved' in page


def test_env_source_shown(app, dev):
    app.config['RESEND_API_KEY'] = 're_fromenv_ZZZZ9876'
    page = dev.get('/admin/integrations').data.decode()
    assert 'From .env' in page
    assert 're_fromenv_ZZZZ9876' not in page
    assert '9876' in page


def test_invalid_token_treated_as_unset(app, dev):
    _save(dev, api_key=FAKE_KEY)
    app.config['MAIL_FROM'] = ''
    app.config['RESEND_API_KEY'] = 're_envfallback_0000'
    # Rotate the key -> saved ciphertext can't be decrypted.
    app.config['SECRET_KEY'] = 'a-completely-different-secret-key-value-1234567890'
    cache.clear()
    assert integ.get_integration('RESEND_API_KEY') == 're_envfallback_0000'
    st = integ.integration_status('RESEND_API_KEY')
    assert st['needs_reentry'] and st['source'] == 'env'
    assert 'Needs re-entering' in dev.get('/admin/integrations').data.decode()


def test_getter_never_raises_without_table(app):
    _db.drop_all()
    cache.clear()
    app.config['MAIL_FROM'] = 'env@example.org'
    assert integ.get_integration('MAIL_FROM') == 'env@example.org'
    assert integ.get_integration('RESEND_AUDIENCE_ID', 'x') == 'x'


def test_dedicated_encryption_key(app):
    from cryptography.fernet import Fernet
    app.config['INTEGRATIONS_ENCRYPTION_KEY'] = Fernet.generate_key().decode()
    tok = integ.encrypt_value('hello')
    assert integ.decrypt_value(tok) == 'hello'
    app.config['INTEGRATIONS_ENCRYPTION_KEY'] = ''
    assert integ.decrypt_value(tok) is None


def test_send_test_email(app, dev):
    _save(dev, api_key=FAKE_KEY, mail_from='Church <no-reply@church.example.org>')
    resp = mock.Mock(status_code=200, ok=True)
    resp.json.return_value = {'id': 'email_123'}
    with mock.patch('requests.request', return_value=resp) as m1, \
            mock.patch('requests.post', return_value=resp) as m2:
        r = dev.post('/admin/integrations/test', follow_redirects=True)
    assert r.status_code == 200
    page = r.data.decode()
    assert FAKE_KEY not in page
    assert 'Sent to developer@church.example.org' in page
    assert m1.called or m2.called
    assert IntegrationSettingLog.query.filter_by(action='test_sent').count() == 1


def test_send_test_email_failure_redacts(app, dev):
    _save(dev, api_key=FAKE_KEY, mail_from='no-reply@church.example.org')
    from app import resend_client
    err = resend_client.ResendError(403, 'validation_error', f'bad key {FAKE_KEY}')
    with mock.patch.object(resend_client, 'send_email', side_effect=err):
        r = dev.post('/admin/integrations/test', follow_redirects=True)
    page = r.data.decode()
    assert FAKE_KEY not in page
    assert 'Send failed' in page and '[redacted]' in page


# ------------------------------------------------------------- reCAPTCHA ---
# Storage slot only (no verification wired into any form). Mirrors the
# existing Paystack/Resend/Vynfy pattern: site key is public (shown in full,
# never masked); secret key is masked like every other secret.

RECAPTCHA_SITE = '6Lc' + 'S' * 37
RECAPTCHA_SECRET = '6Lc' + 's' * 37


def test_recaptcha_fields_visible_to_developer(dev):
    page = dev.get('/admin/integrations').data.decode()
    assert 'Security: reCAPTCHA' in page
    assert 'reCAPTCHA site key' in page
    assert 'reCAPTCHA secret key' in page


@pytest.mark.parametrize('role', ['pastor', 'admin'])
def test_recaptcha_fields_not_reachable_by_pastor_or_admin(app, role):
    # The whole /admin/integrations page (and hence these fields) is
    # @developer_required; confirms the new fields inherit that, same as
    # test_pastor_and_admin_forbidden above.
    c = _login(app, role)
    assert c.get('/admin/integrations').status_code == 403


def test_recaptcha_save_masks_secret_shows_site_key_plain(app, dev):
    r = _save(dev, recaptcha_site_key=RECAPTCHA_SITE, recaptcha_secret_key=RECAPTCHA_SECRET)
    assert r.status_code == 302

    site_row = IntegrationSetting.query.filter_by(setting_key='RECAPTCHA_SITE_KEY').one()
    assert site_row.is_secret is False
    assert RECAPTCHA_SITE not in site_row.value_encrypted
    secret_row = IntegrationSetting.query.filter_by(setting_key='RECAPTCHA_SECRET_KEY').one()
    assert secret_row.is_secret is True
    assert RECAPTCHA_SECRET not in secret_row.value_encrypted

    assert integ.get_integration('RECAPTCHA_SITE_KEY') == RECAPTCHA_SITE
    assert integ.get_integration('RECAPTCHA_SECRET_KEY') == RECAPTCHA_SECRET

    page = dev.get('/admin/integrations').data.decode()
    assert RECAPTCHA_SITE in page          # public key: shown in full, not masked
    assert RECAPTCHA_SECRET not in page    # secret key: never rendered back
    assert '••••' in page

    logs = {l.setting_key: l.action for l in IntegrationSettingLog.query.all()}
    assert logs == {'RECAPTCHA_SITE_KEY': 'saved', 'RECAPTCHA_SECRET_KEY': 'saved'}
    assert all(l.admin_id is not None for l in IntegrationSettingLog.query.all())


def test_recaptcha_blank_secret_keeps_current_value(app, dev):
    _save(dev, recaptcha_secret_key=RECAPTCHA_SECRET)
    _save(dev, recaptcha_secret_key='', recaptcha_site_key=RECAPTCHA_SITE)
    assert integ.get_integration('RECAPTCHA_SECRET_KEY') == RECAPTCHA_SECRET
    assert integ.get_integration('RECAPTCHA_SITE_KEY') == RECAPTCHA_SITE


def test_recaptcha_remove_saved_key_is_audited(app, dev):
    _save(dev, recaptcha_secret_key=RECAPTCHA_SECRET)
    r = dev.post('/admin/integrations/remove', data={'key': 'RECAPTCHA_SECRET_KEY'})
    assert r.status_code == 302
    assert IntegrationSetting.query.filter_by(setting_key='RECAPTCHA_SECRET_KEY').first() is None
    assert integ.get_integration('RECAPTCHA_SECRET_KEY') is None
    assert IntegrationSettingLog.query.filter_by(
        setting_key='RECAPTCHA_SECRET_KEY', action='removed').count() == 1


def test_recaptcha_invalid_secret_rejected(app, dev):
    r = _save(dev, recaptcha_secret_key='bad key with spaces')
    assert r.status_code == 200
    assert IntegrationSetting.query.filter_by(setting_key='RECAPTCHA_SECRET_KEY').first() is None
