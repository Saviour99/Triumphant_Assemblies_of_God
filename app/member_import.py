"""
Bulk member import: parse an uploaded CSV / .xlsx file, validate every row
and build a preview; then insert the rows that passed. Routes live in
app/admin_member_import.py.

- Headers are matched case-insensitively against FIELD_SPECS aliases
  ("Full name" or "First name" + "Last name", "Email", "Phone", ...).
  Columns that don't map to a Member field are ignored and listed.
- Validation: name + email required; email syntax only (no DNS lookups for
  a bulk file); phone normalised with site_settings.normalize_phone; text
  trimmed and sanitize_text(single_line=True); dates (only for date
  fields the Member model actually has) in DD/MM/YYYY, YYYY-MM-DD or
  Excel serial form.
- Duplicates (existing member email, case-insensitive, or the same email
  earlier in the file) are skipped, never merged into an existing record.
- .xlsx is read with openpyxl read_only + data_only=True: cell values only,
  formulas are never evaluated. Macro files (.xlsm, or an .xlsx containing
  vbaProject.bin) and legacy .xls are rejected.
- Imported members: active, a Member ID, created now, and an unusable
  password (they use "Forgot password" to choose one). Nobody is emailed.
- Inserts are single-row ORM adds, flushed in batches, committed once.
  Nothing here ever deletes a member row.
"""

import csv
import io
import json
import os
import re
import secrets
import time
import zipfile
from datetime import date, datetime, timedelta

from email_validator import EmailNotValidError, validate_email as _validate_email_lib

from app.site_settings import normalize_phone
from app.utils import sanitize_text

MAX_ROWS = 2000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_COLUMNS = 60
MAX_XLSX_UNZIPPED_BYTES = 60 * 1024 * 1024  # zip-bomb guard
PREVIEW_TTL_SECONDS = 30 * 60
BATCH_SIZE = 200
ALLOWED_EXTENSIONS = ('csv', 'xlsx')
TOKEN_RE = re.compile(r'^[A-Za-z0-9_-]{20,64}$')

# An unusable password hash: werkzeug's check_password_hash() returns False
# for anything without the "method$salt$hash" shape, so no password can
# ever match it. A random suffix keeps each row distinct.
UNUSABLE_PASSWORD_PREFIX = '!imported:'


class ImportFileError(ValueError):
    """The file as a whole can't be imported (wrong type, too big, no
    header, too many rows...). The message is safe to show the admin."""


# ------------------------------------------------------------ field mapping

def _norm_header(raw):
    s = str(raw or '').strip().lower()
    s = re.sub(r'[_\-.:/]+', ' ', s)
    s = re.sub(r'[^a-z0-9 ]', '', s)
    return re.sub(r'\s+', ' ', s).strip()


# attr, label, aliases (normalised), kind. Only specs whose attr exists on
# Member (or the name parts, which build full_name) are active, so a field
# added to the model later is picked up by adding it here.
FIELD_SPECS = [
    ('full_name', 'Full name', ('full name', 'fullname', 'name', 'member name', 'names'), 'text'),
    ('first_name', 'First name', ('first name', 'firstname', 'given name', 'forename', 'first'), 'part'),
    ('middle_name', 'Middle name', ('middle name', 'middlename', 'other names', 'other name', 'middle'), 'part'),
    ('last_name', 'Last name', ('last name', 'lastname', 'surname', 'family name', 'last'), 'part'),
    ('email', 'Email', ('email', 'email address', 'e mail', 'e mail address', 'mail'), 'email'),
    ('phone', 'Phone', ('phone', 'phone number', 'mobile', 'mobile number', 'telephone', 'tel',
                        'cell', 'contact', 'contact number', 'whatsapp', 'whatsapp number'), 'phone'),
    ('gender', 'Gender', ('gender', 'sex'), 'gender'),
    ('date_of_birth', 'Date of birth', ('date of birth', 'dob', 'birthday', 'birth date', 'birthdate'), 'date'),
    ('address', 'Address', ('address', 'home address', 'residential address', 'location'), 'text'),
]
NAME_PARTS = ('first_name', 'middle_name', 'last_name')
REQUIRED = ('full_name', 'email')


def active_specs():
    from app.models import Member
    return [s for s in FIELD_SPECS if s[0] in NAME_PARTS or hasattr(Member, s[0])]


def template_headers():
    """Headers for the downloadable template CSV."""
    return [label for attr, label, _, _ in active_specs() if attr not in NAME_PARTS]


def map_headers(headers):
    """-> (mapping {col_index: attr}, ignored [header text], columns
    [{'header', 'attr', 'label'}]). First matching column wins."""
    alias_to_attr = {}
    labels = {}
    for attr, label, aliases, _ in active_specs():
        labels[attr] = label
        for a in aliases:
            alias_to_attr.setdefault(a, attr)
    mapping, ignored, columns, used = {}, [], [], set()
    for idx, raw in enumerate(headers):
        text = str(raw or '').strip()
        attr = alias_to_attr.get(_norm_header(raw))
        if attr and attr not in used:
            used.add(attr)
            mapping[idx] = attr
            columns.append({'header': text, 'attr': attr, 'label': labels[attr]})
        elif text:
            ignored.append(text)
            columns.append({'header': text, 'attr': None, 'label': None})
    return mapping, ignored, columns


# ------------------------------------------------------------ value parsing

def _cell_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (datetime, date)):
        return value.strftime('%Y-%m-%d')
    return str(value).strip()


def _clean(value, max_length=255):
    return sanitize_text(_cell_text(value), single_line=True, max_length=max_length) or ''


EXCEL_EPOCH = date(1899, 12, 30)
DATE_FORMATS = ('%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y', '%Y-%m-%d', '%Y/%m/%d',
                '%d/%m/%y', '%d %b %Y', '%d %B %Y', '%b %d %Y', '%B %d %Y')


def parse_date(value):
    """date or None. Accepts datetime/date cells, Excel serial numbers
    (days since 1899-12-30) and DD/MM/YYYY, YYYY-MM-DD and similar text.
    Day-first: 03/04/1990 is 3 April (the Ghana convention)."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1 <= value < 2958466:  # up to 9999-12-31
            return EXCEL_EPOCH + timedelta(days=int(value))
        return None
    s = re.sub(r'\s+', ' ', str(value).strip().replace(',', ''))
    if re.fullmatch(r'\d{4,5}(\.0+)?', s):
        return parse_date(float(s))
    s = re.sub(r'(\d)(st|nd|rd|th)\b', r'\1', s, flags=re.I)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_phone(value):
    """(normalised E.164 or None, error or None). Excel often stores a
    Ghana number as an integer and drops the leading 0 (241234567)."""
    text = _cell_text(value)
    if not text:
        return None, None
    if re.fullmatch(r'[2-9]\d{8}', text):
        text = '0' + text
    e164 = normalize_phone(text)
    if not e164:
        return None, f'phone "{text[:30]}" is not a valid number'
    return e164, None


GENDERS = {'m': 'Male', 'male': 'Male', 'man': 'Male', 'f': 'Female', 'female': 'Female', 'woman': 'Female'}


def parse_email(value):
    text = _cell_text(value).lower()
    if not text:
        return None, 'email is missing'
    try:
        result = _validate_email_lib(text, check_deliverability=False)
    except EmailNotValidError:
        return None, f'email "{text[:60]}" is not valid'
    return result.normalized.lower(), None


_FORMULA_START = ('=', '+', '@')


def build_row(raw_cells, mapping):
    """One data row -> (values dict, list of error strings)."""
    raw = {}
    for idx, attr in mapping.items():
        raw[attr] = raw_cells[idx] if idx < len(raw_cells) else None
    values, errors = {}, []

    name = _clean(raw.get('full_name'))
    if not name:
        name = ' '.join(p for p in (_clean(raw.get(k)) for k in NAME_PARTS) if p)
    if not name:
        errors.append('name is missing')
    elif name.startswith(_FORMULA_START):
        errors.append('name looks like a spreadsheet formula')
    values['full_name'] = name

    email, err = parse_email(raw.get('email'))
    values['email'] = email or _clean(raw.get('email'))
    if err:
        errors.append(err)

    if 'phone' in mapping.values():
        phone, err = parse_phone(raw.get('phone'))
        values['phone'] = phone
        if err:
            errors.append(err)

    for attr, label, _, kind in active_specs():
        if attr in values or attr in NAME_PARTS or attr not in mapping.values():
            continue
        cell = raw.get(attr)
        if kind == 'date':
            if _cell_text(cell):
                d = parse_date(cell)
                if d is None or d > date.today() or d.year < 1900:
                    errors.append(f'{label.lower()} "{_cell_text(cell)[:20]}" is not a valid date')
                values[attr] = d.isoformat() if d else None
            else:
                values[attr] = None
        elif kind == 'gender':
            text = _clean(cell, 20)
            if text and text.lower() not in GENDERS:
                errors.append(f'gender "{text}" not recognised (use Male or Female)')
            values[attr] = GENDERS.get(text.lower()) if text else None
        else:
            values[attr] = _clean(cell) or None
    return values, errors


# ------------------------------------------------------------ file reading

def _read_csv(data):
    for encoding in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if '\x00' in text:
        raise ImportFileError('That file does not look like a CSV text file.')
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text, newline=''), dialect)
    for row in reader:
        yield row


def _read_xlsx(data):
    if not data.startswith(b'PK\x03\x04'):
        raise ImportFileError('That file is not a valid Excel (.xlsx) workbook.')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile:
        raise ImportFileError('That file is not a valid Excel (.xlsx) workbook.')
    names = [i.filename.lower() for i in infos]
    if any(n.endswith('vbaproject.bin') for n in names):
        raise ImportFileError('Workbooks with macros are not accepted. Save it as a plain .xlsx or CSV.')
    if sum(i.file_size for i in infos) > MAX_XLSX_UNZIPPED_BYTES:
        raise ImportFileError('That workbook is too large to import.')

    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - any openpyxl parse failure
        raise ImportFileError('That Excel file could not be read. Try saving it again as .xlsx or CSV.')
    try:
        ws = wb.worksheets[0]
        for row in ws.iter_rows(values_only=True):
            yield list(row)
    finally:
        wb.close()


def parse_upload(filename, data):
    """Parse an uploaded file -> preview dict (without token/admin info).
    Raises ImportFileError for a file that can't be imported at all."""
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext in ('xlsm', 'xltm', 'xlsb'):
        raise ImportFileError('Macro-enabled workbooks are not accepted. Save it as a plain .xlsx or CSV.')
    if ext == 'xls':
        raise ImportFileError('Old Excel (.xls) files are not supported. In Excel choose '
                              'Save As > Excel Workbook (.xlsx), or CSV.')
    if ext not in ALLOWED_EXTENSIONS:
        raise ImportFileError('Upload a CSV or Excel (.xlsx) file.')
    if not data:
        raise ImportFileError('That file is empty.')
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError(f'That file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.')

    rows_iter = _read_csv(data) if ext == 'csv' else _read_xlsx(data)

    headers = None
    header_line = 0
    rows = []
    line = 0
    for cells in rows_iter:
        line += 1
        if not any(_cell_text(c) for c in cells):
            continue
        if headers is None:
            headers = [_cell_text(c) for c in cells][:MAX_COLUMNS]
            header_line = line
            continue
        if len(rows) >= MAX_ROWS:
            raise ImportFileError(f'That file has more than {MAX_ROWS:,} members. '
                                  'Split it into smaller files and import them one at a time.')
        rows.append((line, list(cells)[:MAX_COLUMNS]))

    if headers is None:
        raise ImportFileError('That file has no header row.')
    mapping, ignored, columns = map_headers(headers)
    mapped = set(mapping.values())
    if 'email' not in mapped or not ('full_name' in mapped or mapped & set(NAME_PARTS)):
        raise ImportFileError('Could not find the required columns. The first row needs '
                              'headers for the name ("Full name", or "First name" and '
                              '"Last name") and "Email". Download the template to see the format.')
    if not rows:
        raise ImportFileError('That file has a header row but no members under it.')

    parsed = []
    for line_no, cells in rows:
        values, errors = build_row(cells, mapping)
        parsed.append({'line': line_no, 'values': values,
                       'status': 'invalid' if errors else 'add',
                       'reason': '; '.join(errors)})
    return {
        'filename': filename[:200],
        'header_line': header_line,
        'columns': columns,
        'ignored': ignored,
        'fields': [attr for attr, _, _, _ in active_specs()
                   if attr not in NAME_PARTS and (attr in mapped or attr == 'full_name')],
        'rows': parsed,
    }


def mark_duplicates(rows, existing_emails):
    """Flag rows whose email is already a member, or repeats an earlier row
    of the file. Mutates and returns rows."""
    first_line = {}
    for row in rows:
        if row['status'] != 'add':
            continue
        email = row['values']['email']
        if email in existing_emails:
            row['status'] = 'duplicate'
            row['reason'] = 'a member with this email already exists'
        elif email in first_line:
            row['status'] = 'duplicate'
            row['reason'] = f'same email as row {first_line[email]} of this file'
        else:
            first_line[email] = row['line']
    return rows


def existing_member_emails(emails):
    """Lower-cased emails from `emails` that already belong to a member."""
    from sqlalchemy import func
    from app.models import Member
    emails = sorted({e for e in emails if e})
    found = set()
    for i in range(0, len(emails), 500):
        chunk = emails[i:i + 500]
        found.update(e.lower() for (e,) in Member.query.with_entities(Member.email)
                     .filter(func.lower(Member.email).in_(chunk)))
    return found


def summarize(rows):
    counts = {'add': 0, 'duplicate': 0, 'invalid': 0}
    for r in rows:
        counts[r['status']] = counts.get(r['status'], 0) + 1
    counts['total'] = len(rows)
    return counts


# ------------------------------------------------------------ preview storage

def _store_dir(instance_path):
    path = os.path.join(instance_path, 'member_imports')
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def _path(instance_path, token, suffix='.json'):
    if not TOKEN_RE.match(token or ''):
        return None
    return os.path.join(_store_dir(instance_path), token + suffix)


def purge_expired(instance_path, now=None):
    """Remove preview/result temp files older than the TTL (files only,
    never database rows)."""
    now = now or time.time()
    directory = _store_dir(instance_path)
    for name in os.listdir(directory):
        full = os.path.join(directory, name)
        try:
            if now - os.path.getmtime(full) > PREVIEW_TTL_SECONDS:
                os.remove(full)
        except OSError:
            pass


def save_preview(instance_path, preview):
    token = secrets.token_urlsafe(24)
    preview = dict(preview, token=token, created=time.time())
    path = _path(instance_path, token)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump(preview, fh)
    return token


def _load(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if time.time() - data.get('created', 0) > PREVIEW_TTL_SECONDS:
        return None
    return data


def load_preview(instance_path, token):
    return _load(_path(instance_path, token))


def load_result(instance_path, token):
    return _load(_path(instance_path, token, '.done.json'))


def claim_preview(instance_path, token):
    """Atomically take a preview for importing (rename), so a double-click
    or a second tab can't import the same file twice. Returns the preview
    or None if it's gone, expired or already claimed."""
    src = _path(instance_path, token)
    if not src:
        return None
    dst = _path(instance_path, token, '.importing.json')
    try:
        os.rename(src, dst)
    except OSError:
        return None
    data = _load(dst)
    return data


def save_result(instance_path, token, result):
    result = dict(result, created=time.time())
    path = _path(instance_path, token, '.done.json')
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(result, fh)
    try:
        os.remove(_path(instance_path, token, '.importing.json'))
    except OSError:
        pass


def release_claim(instance_path, token):
    """Import failed: put the preview back so the admin can retry."""
    try:
        os.rename(_path(instance_path, token, '.importing.json'), _path(instance_path, token))
    except OSError:
        pass


# ------------------------------------------------------------ import

def run_import(preview, session, attempts=3):
    """Insert every 'add' row of `preview`. Re-checks duplicates first (an
    email may have registered since the preview). One transaction, flushed
    every BATCH_SIZE rows; retried from scratch on an IntegrityError race.
    Returns (added_count, rows) where rows carry their final status."""
    from sqlalchemy.exc import IntegrityError
    from app.models import Member
    from app.member_codes import code_in_use_sa, unique_member_code

    for attempt in range(attempts):
        rows = [dict(r) for r in preview['rows']]
        candidates = [r for r in rows if r['status'] == 'add']
        existing = existing_member_emails(r['values']['email'] for r in candidates)
        now = datetime.utcnow()
        taken = set()
        exists = code_in_use_sa(session)
        added = 0
        try:
            for r in candidates:
                v = r['values']
                if v['email'] in existing:
                    r['status'] = 'duplicate'
                    r['reason'] = 'a member with this email already exists'
                    continue
                member = Member(
                    full_name=v['full_name'], email=v['email'], phone=v.get('phone'),
                    is_active_member=True, created_at=now, updated_at=now,
                    password_hash=UNUSABLE_PASSWORD_PREFIX + secrets.token_hex(16),
                )
                for attr, _, _, kind in active_specs():
                    if attr in ('full_name', 'email', 'phone') or attr in NAME_PARTS or attr not in v:
                        continue
                    val = v[attr]
                    if kind == 'date' and val:
                        val = date.fromisoformat(val)
                    setattr(member, attr, val)
                member.member_code = unique_member_code(exists, taken)
                session.add(member)
                r['member_code'] = member.member_code
                added += 1
                if added % BATCH_SIZE == 0:
                    session.flush()
            session.commit()
            return added, rows
        except IntegrityError:
            session.rollback()
            if attempt == attempts - 1:
                raise
    return 0, preview['rows']


# ------------------------------------------------------------ CSV output

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def csv_safe(value):
    """Neutralise spreadsheet formula injection in exported cells."""
    s = '' if value is None else str(value)
    return "'" + s if s.startswith(_FORMULA_PREFIXES) else s


def skipped_rows_csv(rows, fields):
    buf = io.StringIO()
    writer = csv.writer(buf)
    labels = {attr: label for attr, label, _, _ in FIELD_SPECS}
    writer.writerow(['Row', 'Status', 'Reason'] + [labels.get(f, f) for f in fields])
    for r in rows:
        if r['status'] == 'add':
            continue
        status = 'Duplicate (skipped)' if r['status'] == 'duplicate' else 'Invalid'
        writer.writerow([r['line'], status, csv_safe(r['reason'])]
                        + [csv_safe(r['values'].get(f)) for f in fields])
    return '﻿' + buf.getvalue()


def template_csv():
    buf = io.StringIO()
    csv.writer(buf).writerow(template_headers())
    return '﻿' + buf.getvalue()


def members_export_csv(members):
    """The symmetric counterpart to the CSV import above: every member's
    core fields, in the same column labels used throughout this module,
    plus the fields the import template doesn't carry (Member ID, Active,
    Registered)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['Member ID', 'Full name', 'Email', 'Phone', 'Date of birth', 'Active', 'Registered'])
    for m in members:
        writer.writerow([
            csv_safe(m.member_code),
            csv_safe(m.full_name),
            csv_safe(m.email),
            csv_safe(m.phone),
            m.date_of_birth.isoformat() if m.date_of_birth else '',
            'Yes' if m.is_active_member else 'No',
            m.created_at.strftime('%Y-%m-%d') if m.created_at else '',
        ])
    return '﻿' + buf.getvalue()
