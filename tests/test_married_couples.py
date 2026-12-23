"""
Married couples (People > Married couples, app/admin_married_couples.py)
+ the wedding-anniversary SMS (`flask sms send-anniversaries`,
app/sms_notifications.py). Same shape as the Member birthday SMS tested
in tests/test_sms.py, just for MarriedCouple rows.

Self-contained: throwaway SQLite file in pytest's tmp_path, same pattern
as tests/test_sms.py / tests/test_ministries.py.
"""
import json
from datetime import date, timedelta
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, MarriedCouple

PASSWORD = 'Secret123!'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'couples.db'}")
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


def _wedding_for(target, year=2000):
    """A wedding date sharing target's month/day (year is irrelevant to
    the anniversary check) — dodges the Feb-29-on-a-non-leap-year crash."""
    try:
        return date(year, target.month, target.day)
    except ValueError:
        return date(year, 3, 1)


COUPLE_FORM_DATA = {
    'husband_name': 'Kwame Owusu',
    'husband_phone': '0244000010',
    'wife_name': 'Abena Owusu',
    'wife_phone': '0244000011',
    'wedding_date': '2010-06-12',
}


# ============ Admin CRUD + permissions ============

@pytest.fixture
def perms_app(db):
    _add_admin('pastor', 'pastor@church.example.org', 'pastor')
    _add_admin('limited', 'limited@church.example.org', 'admin', ['dashboard'])
    _add_admin('granted', 'granted@church.example.org', 'admin', ['married_couples'])
    _add_admin('legacy', 'legacy@church.example.org', 'admin')  # NULL = full access
    db.session.commit()


def test_married_couples_denied_without_permission(client, perms_app):
    _login(client, 'limited@church.example.org')
    resp = client.get('/admin/married-couples')
    assert resp.status_code == 302
    assert resp.headers['Location'].endswith('/admin/dashboard')


def test_married_couples_allowed_with_granted_permission(client, perms_app):
    _login(client, 'granted@church.example.org')
    assert client.get('/admin/married-couples').status_code == 200


def test_married_couples_allowed_for_legacy_null_permissions(client, perms_app):
    _login(client, 'legacy@church.example.org')
    assert client.get('/admin/married-couples').status_code == 200


def test_married_couples_allowed_for_pastor(client, perms_app):
    _login(client, 'pastor@church.example.org')
    assert client.get('/admin/married-couples').status_code == 200


def test_add_edit_delete_couple(client, perms_app, db):
    _login(client, 'pastor@church.example.org')

    resp = client.post('/admin/married-couples/add', data=COUPLE_FORM_DATA, follow_redirects=False)
    assert resp.status_code == 302
    couple = MarriedCouple.query.filter_by(husband_name='Kwame Owusu').first()
    assert couple is not None
    # Stored E.164-normalised (app/site_settings.py::normalize_phone), same
    # convention as Member/VolunteerApplication phone numbers — not the
    # raw '0244000010' the form posted.
    assert couple.husband_phone == '+233244000010'
    assert couple.wife_name == 'Abena Owusu'
    assert couple.wedding_date == date(2010, 6, 12)

    resp = client.get('/admin/married-couples')
    assert resp.status_code == 200
    assert b'Kwame Owusu' in resp.data
    assert b'Abena Owusu' in resp.data

    edit_data = dict(COUPLE_FORM_DATA, husband_name='Kwame Mensah-Owusu')
    resp = client.post(f'/admin/married-couples/{couple.id}/edit', data=edit_data, follow_redirects=False)
    assert resp.status_code == 302
    refreshed = db.session.get(MarriedCouple, couple.id)
    assert refreshed.husband_name == 'Kwame Mensah-Owusu'

    resp = client.post(f'/admin/married-couples/{couple.id}/delete', follow_redirects=False)
    assert resp.status_code == 302
    assert db.session.get(MarriedCouple, couple.id) is None


def test_add_couple_rejects_invalid_phone_numbers(client, perms_app, db):
    _login(client, 'pastor@church.example.org')
    bad_data = dict(COUPLE_FORM_DATA, husband_phone='not-a-number')
    resp = client.post('/admin/married-couples/add', data=bad_data, follow_redirects=False)
    assert resp.status_code == 200  # re-renders the form with an error, no redirect
    assert MarriedCouple.query.count() == 0


def test_add_couple_rejects_missing_wife_phone(client, perms_app, db):
    _login(client, 'pastor@church.example.org')
    bad_data = dict(COUPLE_FORM_DATA, wife_phone='')
    resp = client.post('/admin/married-couples/add', data=bad_data, follow_redirects=False)
    assert resp.status_code == 200
    assert MarriedCouple.query.count() == 0


# ============ `flask sms send-anniversaries` ============

def test_anniversary_command_sends_two_distinct_messages_for_todays_weddings(app, db):
    today = date.today()
    not_today = today - timedelta(days=30)

    anniversary_couple = MarriedCouple(
        husband_name='Kojo Mensah', husband_phone='0244000020',
        wife_name='Afua Mensah', wife_phone='0244000021',
        wedding_date=_wedding_for(today),
    )
    other_couple = MarriedCouple(
        husband_name='Yaw Boateng', husband_phone='0244000022',
        wife_name='Akosua Boateng', wife_phone='0244000023',
        wedding_date=_wedding_for(not_today),
    )
    db.session.add_all([anniversary_couple, other_couple])
    db.session.commit()

    runner = app.test_cli_runner()
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send:
        result = runner.invoke(args=['sms', 'send-anniversaries'])
    assert result.exit_code == 0, result.output

    assert mock_send.call_count == 2
    calls_by_number = {c.args[0]: c.args[1] for c in mock_send.call_args_list}
    assert set(calls_by_number) == {'+233244000020', '+233244000021'}
    husband_msg = calls_by_number['+233244000020']
    wife_msg = calls_by_number['+233244000021']
    assert 'Kojo' in husband_msg and 'Afua' in husband_msg
    assert 'Afua' in wife_msg and 'Kojo' in wife_msg
    assert husband_msg != wife_msg

    refreshed = db.session.get(MarriedCouple, anniversary_couple.id)
    assert refreshed.last_anniversary_sms_sent_date == today
    refreshed_other = db.session.get(MarriedCouple, other_couple.id)
    assert refreshed_other.last_anniversary_sms_sent_date is None


def test_anniversary_command_does_not_double_send_same_day(app, db):
    today = date.today()
    couple = MarriedCouple(
        husband_name='Kwabena Asante', husband_phone='0244000024',
        wife_name='Adwoa Asante', wife_phone='0244000025',
        wedding_date=_wedding_for(today),
    )
    db.session.add(couple)
    db.session.commit()

    runner = app.test_cli_runner()
    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send1:
        runner.invoke(args=['sms', 'send-anniversaries'])
    assert mock_send1.call_count == 2

    with mock.patch('app.sms_notifications.send_sms', return_value={'ok': True}) as mock_send2:
        result2 = runner.invoke(args=['sms', 'send-anniversaries'])
    assert result2.exit_code == 0, result2.output
    assert mock_send2.call_count == 0


def test_anniversary_command_sends_other_spouse_even_if_one_fails(app, db):
    today = date.today()
    couple = MarriedCouple(
        husband_name='Nana Owusu', husband_phone='0244000026',
        wife_name='Esi Owusu', wife_phone='0244000027',
        wedding_date=_wedding_for(today),
    )
    db.session.add(couple)
    db.session.commit()

    from app import vynfy_client

    def _side_effect(phone, message):
        if phone == '+233244000026':
            raise vynfy_client.VynfyError('simulated failure')
        return {'ok': True}

    runner = app.test_cli_runner()
    with mock.patch('app.sms_notifications.send_sms', side_effect=_side_effect) as mock_send:
        result = runner.invoke(args=['sms', 'send-anniversaries'])
    assert result.exit_code == 0, result.output
    assert mock_send.call_count == 2

    refreshed = db.session.get(MarriedCouple, couple.id)
    # Marked as attempted today even though the husband's send failed —
    # best-effort, never retry-looped.
    assert refreshed.last_anniversary_sms_sent_date == today
