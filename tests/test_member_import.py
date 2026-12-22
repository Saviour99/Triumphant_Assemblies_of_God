"""
Bulk member import (app/member_import.py + app/admin_member_import.py):
CSV and XLSX upload -> preview -> confirm -> summary + skipped-rows CSV.
Duplicates skipped, invalid rows reported, formulas never executed,
'members' permission enforced, previews bound to their uploader.

Self-contained: throwaway SQLite file + instance dir in pytest's tmp_path.
"""
import csv
import io
import json
import re
from datetime import date

import pytest
from openpyxl import Workbook

import config as config_module
from app import create_app, db as _db, cache
from app import member_import as mi
from app.member_codes import is_member_code
from app.models import Admin, Member

PASSWORD = 'Secret123!'


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'import.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    application = create_app('testing')
    application.config['RATELIMIT_ENABLED'] = False
    application.instance_path = str(tmp_path / 'instance')
    with application.app_context():
        _db.create_all()
        cache.clear()
        usher = Admin(username='usher', email='usher@church.example.org', role='admin')
        usher.permissions = json.dumps(['dashboard', 'members'])
        helper = Admin(username='helper', email='helper@church.example.org', role='admin')
        helper.permissions = json.dumps(['dashboard', 'messages'])
        other = Admin(username='other', email='other@church.example.org', role='admin')
        other.permissions = json.dumps(['dashboard', 'members'])
        for a in (usher, helper, other):
            a.set_password(PASSWORD)
        existing = Member(full_name='Existing Member', email='existing@example.com')
        existing.set_password('MemberPass123!')
        _db.session.add_all([usher, helper, other, existing])
        _db.session.commit()
        yield application
        _db.session.remove()


def _admin(app, email='usher@church.example.org'):
    # The fixture keeps one app context pushed for the whole test, so Flask
    # reuses it for every request and flask_login's cached `g._login_user`
    # would survive into the next client's login (making the login view
    # short-circuit as the previous admin). Clear it per sign-in.
    from flask import g
    g.pop('_login_user', None)
    c = app.test_client()
    r = c.post('/admin/login', data={'email': email, 'password': PASSWORD})
    assert r.status_code == 302
    return c


def _csv_bytes(rows):
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode('utf-8')


def _xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _upload(client, data, name='members.csv'):
    return client.post('/admin/members/import', data={'file': (io.BytesIO(data), name)},
                       content_type='multipart/form-data')


def _token(resp):
    m = re.search(r'/admin/members/import/([A-Za-z0-9_-]{20,64})$', resp.headers['Location'])
    assert m, resp.headers.get('Location')
    return m.group(1)


SAMPLE = [
    ['Full Name', 'EMAIL', 'Phone Number', 'Gender', 'Favourite Hymn'],
    ['Ama Mensah', 'Ama@Example.com', '024 123 4567', 'F', 'Amazing Grace'],
    ['Kofi Boateng', 'kofi@example.com', '', 'M', ''],
    ['Existing Again', 'EXISTING@example.com', '', '', ''],
    ['Ama Twin', 'ama@example.com', '', '', ''],
    ['', 'noname@example.com', '', '', ''],
    ['Bad Email', 'not-an-email', '', '', ''],
    ['Bad Phone', 'badphone@example.com', '12', '', ''],
]


# ---------------------------------------------------------------- unit

def test_header_mapping_case_insensitive_and_ignored():
    from flask import Flask  # noqa: F401
    mapping, ignored, _ = mi.map_headers(['  FULL_NAME ', 'E-mail Address', 'Mobile', 'Shoe size'])
    assert mapping == {0: 'full_name', 1: 'email', 2: 'phone'}
    assert ignored == ['Shoe size']


def test_first_and_last_name_columns(app):
    preview = mi.parse_upload('m.csv', _csv_bytes([
        ['First Name', 'Surname', 'Email'], ['Yaw', 'Asante', 'yaw@example.com']]))
    assert preview['rows'][0]['values']['full_name'] == 'Yaw Asante'
    assert preview['rows'][0]['status'] == 'add'


@pytest.mark.parametrize('value, expected', [
    ('25/12/1990', date(1990, 12, 25)),
    ('1990-12-25', date(1990, 12, 25)),
    ('25-12-1990', date(1990, 12, 25)),
    ('25 Dec 1990', date(1990, 12, 25)),
    (33232, date(1990, 12, 25)),          # Excel serial
    ('33232', date(1990, 12, 25)),
    ('not a date', None),
    ('', None),
])
def test_parse_date(value, expected):
    assert mi.parse_date(value) == expected


def test_parse_phone():
    assert mi.parse_phone('024 123 4567') == ('+233241234567', None)
    assert mi.parse_phone(241234567) == ('+233241234567', None)   # Excel dropped the 0
    assert mi.parse_phone('')[0] is None and mi.parse_phone('')[1] is None
    assert mi.parse_phone('12')[1]


def test_required_columns_missing(app):
    with pytest.raises(mi.ImportFileError):
        mi.parse_upload('m.csv', _csv_bytes([['Name', 'Phone'], ['Yaw', '0241234567']]))


def test_row_limit(app, monkeypatch):
    monkeypatch.setattr(mi, 'MAX_ROWS', 3)
    rows = [['Name', 'Email']] + [[f'M{i}', f'm{i}@example.com'] for i in range(4)]
    with pytest.raises(mi.ImportFileError, match='more than'):
        mi.parse_upload('m.csv', _csv_bytes(rows))


@pytest.mark.parametrize('name', ['m.xlsm', 'm.xls', 'm.txt', 'm.exe'])
def test_rejected_extensions(app, name):
    with pytest.raises(mi.ImportFileError):
        mi.parse_upload(name, b'PK\x03\x04whatever')


def test_xlsx_with_macros_rejected(app):
    import zipfile
    buf = io.BytesIO(_xlsx_bytes([['Name', 'Email']]))
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, 'w') as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr('xl/vbaProject.bin', b'macro')
    with pytest.raises(mi.ImportFileError, match='macros'):
        mi.parse_upload('renamed.xlsx', out.getvalue())


def test_csv_safe():
    assert mi.csv_safe('=1+1') == "'=1+1"
    assert mi.csv_safe('@SUM(A1)') == "'@SUM(A1)"
    assert mi.csv_safe('Ama') == 'Ama'


# ---------------------------------------------------------------- flow

def test_csv_import_end_to_end(app):
    c = _admin(app)
    r = _upload(c, _csv_bytes(SAMPLE))
    assert r.status_code == 302
    token = _token(r)

    page = c.get(f'/admin/members/import/{token}').get_data(as_text=True)
    assert 'Will add' in page and 'Duplicate' in page and 'Invalid' in page
    assert 'Favourite Hymn' in page                  # listed as ignored
    assert Member.query.count() == 1                 # preview adds nothing

    r = c.post(f'/admin/members/import/{token}/confirm')
    assert r.status_code == 302 and r.headers['Location'].endswith(f'/import/{token}/result')

    added = {m.email: m for m in Member.query.all()}
    assert set(added) == {'existing@example.com', 'ama@example.com', 'kofi@example.com'}
    ama = added['ama@example.com']
    assert ama.full_name == 'Ama Mensah'
    assert ama.phone == '+233241234567'
    assert ama.is_active_member is True
    assert is_member_code(ama.member_code)
    assert not ama.check_password('') and not ama.check_password(ama.password_hash)
    assert ama.created_at is not None

    result = c.get(f'/admin/members/import/{token}/result').get_data(as_text=True)
    assert ama.member_code in result

    report = c.get(f'/admin/members/import/{token}/skipped.csv')
    assert report.mimetype == 'text/csv'
    rows = list(csv.reader(io.StringIO(report.get_data(as_text=True).lstrip('﻿'))))
    assert rows[0][:3] == ['Row', 'Status', 'Reason']
    reasons = {r[0]: (r[1], r[2]) for r in rows[1:]}
    assert reasons['4'][0].startswith('Duplicate') and 'already exists' in reasons['4'][1]
    assert reasons['5'][0].startswith('Duplicate') and 'row 2' in reasons['5'][1]
    assert 'name is missing' in reasons['6'][1]
    assert 'email' in reasons['7'][1]
    assert 'phone' in reasons['8'][1]

    # Confirming again can't import twice.
    r = c.post(f'/admin/members/import/{token}/confirm')
    assert r.status_code == 302
    assert Member.query.count() == 3


def test_xlsx_import_and_formulas_not_executed(app):
    wb = Workbook()
    ws = wb.active
    ws.append(['Name', 'Email', 'Phone'])
    ws.append(['Esi Owusu', 'esi@example.com', 241234567])
    ws.append(['=1+1', 'formula@example.com', None])             # formula cell, no cached value
    ws.append(['Ekow Formula', '=CONCAT("a","@b.com")', None])
    out = io.BytesIO()
    wb.save(out)

    c = _admin(app)
    token = _token(_upload(c, out.getvalue(), 'members.xlsx'))
    preview = mi.load_preview(app.instance_path, token)
    by_line = {r['line']: r for r in preview['rows']}
    assert by_line[2]['status'] == 'add'
    assert by_line[2]['values']['phone'] == '+233241234567'
    assert by_line[3]['status'] == 'invalid'                     # formula not evaluated to "2"
    assert by_line[3]['values']['full_name'] != '2'
    assert by_line[4]['status'] == 'invalid'

    c.post(f'/admin/members/import/{token}/confirm')
    assert Member.query.filter_by(email='esi@example.com').one().member_code
    assert Member.query.count() == 2


def test_csv_formula_text_is_rejected_and_escaped_in_report(app):
    c = _admin(app)
    token = _token(_upload(c, _csv_bytes([['Name', 'Email'], ['=HYPERLINK("http://evil")', 'x@example.com']])))
    body = c.get(f'/admin/members/import/{token}/skipped.csv').get_data(as_text=True)
    assert "'=HYPERLINK" in body
    assert Member.query.count() == 1


def test_duplicate_registered_after_preview_is_skipped(app):
    c = _admin(app)
    token = _token(_upload(c, _csv_bytes([['Name', 'Email'], ['Late Comer', 'late@example.com'],
                                          ['On Time', 'ontime@example.com']])))
    m = Member(full_name='Late Comer', email='late@example.com')
    m.set_password('MemberPass123!')
    _db.session.add(m)
    _db.session.commit()
    c.post(f'/admin/members/import/{token}/confirm')
    assert Member.query.filter_by(email='late@example.com').count() == 1
    assert Member.query.filter_by(email='ontime@example.com').count() == 1


def test_bad_file_shows_error(app):
    c = _admin(app)
    r = _upload(c, b'PK\x03\x04junk', 'members.xlsm')
    assert r.status_code == 400
    assert 'Macro-enabled' in r.get_data(as_text=True)


def test_template_csv(app):
    c = _admin(app)
    r = c.get('/admin/members/import/template.csv')
    assert r.status_code == 200 and r.mimetype == 'text/csv'
    header = next(csv.reader(io.StringIO(r.get_data(as_text=True).lstrip('﻿'))))
    assert header[:3] == ['Full name', 'Email', 'Phone']


# ---------------------------------------------------------------- access

def test_permission_required(app):
    c = _admin(app, 'helper@church.example.org')      # no 'members'
    for url in ('/admin/members/import', '/admin/members/import/template.csv'):
        r = c.get(url)
        assert r.status_code == 302 and r.headers['Location'].endswith('/admin/dashboard')
    r = _upload(c, _csv_bytes(SAMPLE))
    assert r.status_code == 302 and r.headers['Location'].endswith('/admin/dashboard')
    assert Member.query.count() == 1
    assert app.test_client().get('/admin/members/import').status_code == 302   # anonymous -> login


def test_preview_bound_to_uploader(app):
    token = _token(_upload(_admin(app), _csv_bytes(SAMPLE)))
    other = _admin(app, 'other@church.example.org')
    r = other.get(f'/admin/members/import/{token}')
    assert r.status_code == 302 and r.headers['Location'].endswith('/admin/members/import')
    other.post(f'/admin/members/import/{token}/confirm')
    assert Member.query.count() == 1
    assert other.get(f'/admin/members/import/{token}/skipped.csv').status_code == 404


def test_preview_expires(app, monkeypatch):
    c = _admin(app)
    token = _token(_upload(c, _csv_bytes(SAMPLE)))
    monkeypatch.setattr(mi, 'PREVIEW_TTL_SECONDS', -1)
    r = c.get(f'/admin/members/import/{token}')
    assert r.status_code == 302
    c.post(f'/admin/members/import/{token}/confirm')
    assert Member.query.count() == 1


def test_bad_token_rejected(app):
    c = _admin(app)
    r = c.get('/admin/members/import/..%2F..%2Fetc')
    assert r.status_code in (302, 404)
    assert mi.load_preview(app.instance_path, '../../etc/passwd') is None


def test_members_list_has_import_button(app):
    page = _admin(app).get('/admin/members').get_data(as_text=True)
    assert '/admin/members/import' in page
