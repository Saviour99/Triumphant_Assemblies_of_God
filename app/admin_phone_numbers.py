"""
Messages > Phone numbers: one de-duplicated list of every phone number the
site has collected that the signed-in admin is allowed to see, plus a CSV
download. Registers on admin_bp (imported at the bottom of app/admin.py).

Sources, each gated by its own section permission on top of 'messages':
  - Contact messages (ContactMessage.phone)      - always ('messages')
  - Members (Member.phone)                       - only with 'members'
PrayerRequest and Giving don't store a phone number, so they contribute
nothing (they'd be added here, behind 'prayer_requests' / 'giving', if a
phone column is ever added to them).
"""

import csv
import io
import re
from datetime import datetime, timezone

from flask import Response, current_app, render_template, request
from flask_login import current_user
from flask_sqlalchemy.pagination import Pagination

from app.admin import admin_bp, ADMIN_PAGE_SIZE
from app.decorators import permission_required
from app.models import ContactMessage, Member
from app.site_settings import format_phone, normalize_phone

SOURCE_ORDER = ('Message', 'Member')


# ---------------------------------------------------------------- helpers

def phone_e164(raw):
    return normalize_phone(raw) or ''


def phone_tel(raw):
    """Value for a tel: link — E.164 if it parses, else the typed digits
    (keeping a leading +). '' if there's nothing dialable."""
    e164 = normalize_phone(raw)
    if e164:
        return e164
    raw = (raw or '').strip()
    digits = re.sub(r'\D', '', raw)
    if not digits:
        return ''
    return ('+' if raw.startswith('+') else '') + digits


def phone_wa(raw):
    """wa.me link digits (country code, no +) — only for numbers that parse."""
    e164 = normalize_phone(raw)
    return e164[1:] if e164 else ''


@admin_bp.app_template_filter('phone_tel')
def _phone_tel_filter(raw):
    return phone_tel(raw)


@admin_bp.app_template_filter('phone_wa')
def _phone_wa_filter(raw):
    return phone_wa(raw)


@admin_bp.app_template_filter('phone_display')
def _phone_display_filter(raw):
    return format_phone(raw)


def _key(raw):
    """De-duplication key: E.164 when it parses, else the bare digits."""
    return normalize_phone(raw) or re.sub(r'\D', '', raw or '')


def collect_phone_numbers(user):
    """Aggregate phone numbers visible to `user`, newest contact first.
    Returns dicts: number (display), plain (E.164 or as typed), tel, wa, name, sources (list),
    last_contacted (datetime|None), count."""
    rows = []  # (raw, name, source, when)
    if user.can('messages'):
        for raw, name, when in (ContactMessage.query
                                .with_entities(ContactMessage.phone, ContactMessage.name,
                                               ContactMessage.created_at)
                                .filter(ContactMessage.phone.isnot(None), ContactMessage.phone != '')):
            rows.append((raw, name, 'Message', when))
    if user.can('members'):
        for raw, name, when in (Member.query
                                .with_entities(Member.phone, Member.full_name, Member.created_at)
                                .filter(Member.phone.isnot(None), Member.phone != '')):
            rows.append((raw, name, 'Member', when))

    entries = {}
    for raw, name, source, when in rows:
        raw = (raw or '').strip()
        key = _key(raw)
        if not key:
            continue
        e = entries.get(key)
        if e is None:
            e = entries[key] = {
                'number': format_phone(raw), 'plain': normalize_phone(raw) or raw, 'tel': phone_tel(raw), 'wa': phone_wa(raw),
                'name': name or '', 'sources': set(), 'last_contacted': when, 'count': 0,
            }
        e['count'] += 1
        e['sources'].add(source)
        # Name follows the most recent contact.
        if when and (e['last_contacted'] is None or when >= e['last_contacted']):
            e['last_contacted'] = when
            if name:
                e['name'] = name
        elif not e['name'] and name:
            e['name'] = name

    result = list(entries.values())
    for e in result:
        e['sources'] = [s for s in SOURCE_ORDER if s in e['sources']]
    result.sort(key=lambda e: e['last_contacted'] or datetime.min, reverse=True)
    return result


def _filter(entries, q):
    q = (q or '').strip().lower()
    if not q:
        return entries
    q_digits = re.sub(r'\D', '', q)
    # A local '0XX...' search should also match the stored +233 form.
    q_digits_alt = '233' + q_digits[1:] if q_digits.startswith('0') else ''

    def hit(e):
        if q in e['name'].lower() or q in e['number'].lower():
            return True
        digits = re.sub(r'\D', '', e['tel'])
        return bool(q_digits) and (q_digits in digits or (q_digits_alt and q_digits_alt in digits))
    return [e for e in entries if hit(e)]


class ListPagination(Pagination):
    """Flask-SQLAlchemy Pagination over a plain list, so the shared `pager`
    macro (admin/_macros.html) works for this Python-aggregated view."""

    def _query_items(self):
        items = self._query_args['items']
        return items[self._query_offset:self._query_offset + self.per_page]

    def _query_count(self):
        return len(self._query_args['items'])


_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def csv_safe(value):
    """Neutralise spreadsheet formula injection: a cell starting with
    = + - @ (or tab/CR) gets a leading single quote."""
    s = '' if value is None else str(value)
    return "'" + s if s.startswith(_FORMULA_PREFIXES) else s


# ---------------------------------------------------------------- routes

@admin_bp.route('/messages/phone-numbers')
@permission_required('messages')
def phone_numbers_list():
    q = request.args.get('q', '', type=str)[:100]
    entries = _filter(collect_phone_numbers(current_user), q)
    page = max(request.args.get('page', 1, type=int) or 1, 1)
    pagination = ListPagination(page=page, per_page=ADMIN_PAGE_SIZE, error_out=False, items=entries)
    return render_template(
        'admin/phone_numbers_list.html', numbers=pagination.items, pagination=pagination, q=q,
        include_members=current_user.can('members'),
    )


@admin_bp.route('/messages/phone-numbers.csv')
@permission_required('messages')
def phone_numbers_csv():
    # Read-only GET, same permission + filter as the page.
    q = request.args.get('q', '', type=str)[:100]
    entries = _filter(collect_phone_numbers(current_user), q)

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['Phone number', 'Name', 'Sources', 'Last contacted', 'Count'])
    for e in entries:
        writer.writerow([
            csv_safe(e['plain']), csv_safe(e['name']), csv_safe(' / '.join(e['sources'])),
            e['last_contacted'].strftime('%Y-%m-%d %H:%M') if e['last_contacted'] else '',
            e['count'],
        ])

    current_app.logger.info(
        'Phone numbers CSV exported by admin %s (%s): %d rows%s',
        current_user.id, current_user.username, len(entries), f', filter={q!r}' if q else '')

    filename = f"phone-numbers-{datetime.now(timezone.utc):%Y%m%d}.csv"
    resp = Response('﻿' + buf.getvalue(), mimetype='text/csv')  # BOM: Excel reads UTF-8 names
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp
