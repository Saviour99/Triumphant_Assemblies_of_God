"""
Member IDs (members.member_code, app/member_codes.py): format, uniqueness,
collision retry, the init_db.py backfill, and that every creation path
(public registration, admin add) assigns one. Admin search by ID.

Self-contained: throwaway SQLite file in pytest's tmp_path.
"""
import json
import re
import sqlite3
from pathlib import Path

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app import member_codes
from app.member_codes import (
    MEMBER_CODE_ALPHABET, backfill_member_codes, commit_new_member, generate_member_code,
    is_member_code, normalize_member_code, unique_member_code,
)
from app.models import Admin, Member

PASSWORD = 'Secret123!'
ROOT = Path(__file__).resolve().parent.parent


def _no_dns(monkeypatch):
    """WTForms Email(check_deliverability=True) would do DNS lookups."""
    import email_validator
    real = email_validator.validate_email
    monkeypatch.setattr(email_validator, 'validate_email',
                        lambda e, **k: real(e, **dict(k, check_deliverability=False)))


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'ids.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    _no_dns(monkeypatch)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    with application.app_context():
        _db.create_all()
        cache.clear()
        admin = Admin(username='usher', email='usher@church.example.org', role='admin')
        admin.permissions = json.dumps(['dashboard', 'members'])
        admin.set_password(PASSWORD)
        _db.session.add(admin)
        _db.session.commit()
        yield application
        _db.session.remove()


def _admin(app):
    from flask import g
    g.pop('_login_user', None)  # see the note in tests/test_member_import.py
    c = app.test_client()
    r = c.post('/admin/login', data={'email': 'usher@church.example.org', 'password': PASSWORD})
    assert r.status_code == 302
    return c


def _member(name='Ama Mensah', email='ama@example.com', **kw):
    m = Member(full_name=name, email=email, **kw)
    m.set_password('MemberPass123!')
    return m


# ---------------------------------------------------------------- format

def test_code_format_and_alphabet():
    for ch in '0O1IL5S':
        assert ch not in MEMBER_CODE_ALPHABET
    for _ in range(500):
        code = generate_member_code()
        assert len(code) == 7
        assert re.fullmatch(r'[A-Z0-9]{7}', code)
        assert set(code) <= set(MEMBER_CODE_ALPHABET)
        assert is_member_code(code)


def test_codes_are_random():
    codes = {generate_member_code() for _ in range(2000)}
    assert len(codes) == 2000


def test_normalize_member_code():
    assert normalize_member_code(' k7m-4rx q ') == 'K7M4RXQ'
    assert normalize_member_code('K7M4RX') == ''        # too short
    assert normalize_member_code('K0M4RXQ') == ''       # 0 is not in the alphabet
    assert normalize_member_code('') == ''


def test_unique_member_code_skips_taken_and_existing(monkeypatch):
    seq = iter(['BBBBBBB', 'CCCCCCC', 'DDDDDDD'])
    monkeypatch.setattr(member_codes, 'generate_member_code', lambda: next(seq))
    taken = {'BBBBBBB'}
    assert unique_member_code(lambda c: c == 'CCCCCCC', taken) == 'DDDDDDD'
    assert 'DDDDDDD' in taken


def test_unique_member_code_gives_up(monkeypatch):
    monkeypatch.setattr(member_codes, 'generate_member_code', lambda: 'BBBBBBB')
    with pytest.raises(RuntimeError):
        unique_member_code(lambda c: True)


# ---------------------------------------------------------------- model

def test_member_gets_code_on_insert(app):
    m = _member()
    _db.session.add(m)
    _db.session.commit()
    assert is_member_code(m.member_code)


def test_explicit_code_is_kept(app):
    m = _member(member_code='K7M4RXQ')
    _db.session.add(m)
    _db.session.commit()
    assert m.member_code == 'K7M4RXQ'


def test_codes_unique_across_members(app):
    for i in range(50):
        _db.session.add(_member(f'Member {i}', f'm{i}@example.com'))
    _db.session.commit()
    codes = [c for (c,) in _db.session.query(Member.member_code)]
    assert len(codes) == 50 and len(set(codes)) == 50


def test_db_unique_constraint(app):
    from sqlalchemy.exc import IntegrityError
    _db.session.add(_member(member_code='K7M4RXQ'))
    _db.session.commit()
    _db.session.add(_member('Other', 'other@example.com', member_code='K7M4RXQ'))
    with pytest.raises(IntegrityError):
        _db.session.commit()
    _db.session.rollback()


def test_commit_new_member_retries_on_code_collision(app):
    _db.session.add(_member(member_code='K7M4RXQ'))
    _db.session.commit()
    # Simulate a race: the pre-check said free, but another row has it.
    m = _member('Kofi', 'kofi@example.com', member_code='K7M4RXQ')
    _db.session.add(m)
    commit_new_member(m)
    assert is_member_code(m.member_code) and m.member_code != 'K7M4RXQ'
    assert Member.query.count() == 2


def test_commit_new_member_reraises_other_integrity_errors(app):
    from sqlalchemy.exc import IntegrityError
    _db.session.add(_member())
    _db.session.commit()
    dup = _member('Again', 'ama@example.com')
    with pytest.raises(IntegrityError):
        commit_new_member(dup)
    _db.session.rollback()


def test_admin_form_has_no_member_code_field():
    from app.forms import AdminMemberForm
    assert 'member_code' not in AdminMemberForm.__dict__
    assert 'member_code' not in (ROOT / 'app/templates/admin/member_form.html').read_text()


# ---------------------------------------------------------------- backfill

def _legacy_db(tmp_path, rows):
    conn = sqlite3.connect(tmp_path / 'legacy.db')
    conn.execute("""CREATE TABLE members (id INTEGER PRIMARY KEY, full_name TEXT, email TEXT UNIQUE,
                    member_code VARCHAR(12) UNIQUE, updated_at TEXT)""")
    conn.executemany('INSERT INTO members (full_name, email, member_code, updated_at) VALUES (?,?,?,?)',
                     rows)
    conn.commit()
    return conn


def test_backfill_fills_only_missing_and_is_idempotent(tmp_path):
    conn = _legacy_db(tmp_path, [('A', 'a@x.com', None, '2024-01-01'),
                                 ('B', 'b@x.com', 'K7M4RXQ', '2024-01-01'),
                                 ('C', 'c@x.com', None, '2024-01-01')])
    assert backfill_member_codes(conn, placeholder='?') == 2
    rows = conn.execute('SELECT email, member_code, updated_at FROM members ORDER BY id').fetchall()
    assert rows[1][1] == 'K7M4RXQ'                       # existing code untouched
    assert all(is_member_code(r[1]) for r in rows)
    assert len({r[1] for r in rows}) == 3
    assert all(r[2] == '2024-01-01' for r in rows)       # updated_at not bumped
    assert backfill_member_codes(conn, placeholder='?') == 0
    assert conn.execute('SELECT member_code FROM members ORDER BY id').fetchall() == [(r[1],) for r in rows]


def test_backfill_avoids_codes_in_use(tmp_path, monkeypatch):
    conn = _legacy_db(tmp_path, [('A', 'a@x.com', 'BBBBBBB', None), ('B', 'b@x.com', None, None)])
    seq = iter(['BBBBBBB', 'CCCCCCC'])
    monkeypatch.setattr(member_codes, 'generate_member_code', lambda: next(seq))
    assert backfill_member_codes(conn, placeholder='?') == 1
    assert conn.execute('SELECT member_code FROM members WHERE id=2').fetchone()[0] == 'CCCCCCC'


def test_init_db_adds_column_and_backfills():
    src = (ROOT / 'init_db.py').read_text()
    assert "add_column_if_missing(cursor, 'members', 'member_code', 'member_code VARCHAR(12) NULL UNIQUE')" in src
    assert 'backfill_member_codes(conn' in src
    import init_db
    assert init_db._member_codes().MEMBER_CODE_ALPHABET == MEMBER_CODE_ALPHABET


# ---------------------------------------------------------------- creation paths

def test_register_assigns_code(app, monkeypatch):
    monkeypatch.setattr('app.auth._notify_new_member', lambda m: None, raising=False)
    r = app.test_client().post('/members/register', data={
        'full_name': 'Yaw Boateng', 'email': 'yaw@example.com', 'phone': '0241234567',
        'password': 'MemberPass123!', 'confirm_password': 'MemberPass123!'})
    assert r.status_code == 302
    m = Member.query.filter_by(email='yaw@example.com').one()
    assert is_member_code(m.member_code)


def test_admin_add_assigns_code(app):
    c = _admin(app)
    r = c.post('/admin/members/add', data={'full_name': 'Esi Owusu', 'email': 'esi@example.com',
                                           'phone': '', 'password': '', 'is_active_member': 'y'})
    assert r.status_code == 302
    m = Member.query.filter_by(email='esi@example.com').one()
    assert is_member_code(m.member_code)


def test_ids_shown_and_searchable(app):
    m = _member(member_code='K7M4RXQ')
    _db.session.add_all([m, _member('Kwame Other', 'kwame@example.com')])
    _db.session.commit()
    c = _admin(app)
    page = c.get('/admin/members').get_data(as_text=True)
    assert 'K7M4RXQ' in page and 'Import members' in page
    page = c.get('/admin/members?q=k7m-4rxq').get_data(as_text=True)
    assert 'Ama Mensah' in page and 'Kwame Other' not in page
    page = c.get('/admin/members?q=kwame').get_data(as_text=True)
    assert 'Kwame Other' in page and 'Ama Mensah' not in page
    page = c.get(f'/admin/members/{m.id}').get_data(as_text=True)
    assert 'K7M4RXQ' in page


def test_member_profile_shows_id(app):
    m = _member(member_code='K7M4RXQ')
    _db.session.add(m)
    _db.session.commit()
    from flask import g
    g.pop('_login_user', None)
    c = app.test_client()
    r = c.post('/members/login', data={'email': 'ama@example.com', 'password': 'MemberPass123!'})
    assert r.status_code == 302
    assert 'K7M4RXQ' in c.get('/members/profile').get_data(as_text=True)
