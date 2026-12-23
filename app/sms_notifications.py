"""
SMS notifications to Members, sent over the Vynfy transport in
app/vynfy_client.py (app/vynfy_client.py::send_sms). Phone numbers are
always normalised first with app.site_settings.normalize_phone — the one
phone normalizer this codebase has — so a blank or unparsable number is
skipped rather than sent somewhere wrong.

Three features, all best-effort (never raise past this module, never
block/slow down the caller's own request):

* Welcome SMS — send_welcome_sms(), called once from app/auth.py::register
  right after a member account is created. Skips silently if the member
  has no phone number.
* Bulk SMS — send_bulk_sms(), used by the admin "Bulk SMS" section
  (app/admin_sms.py) to message every Member with a usable phone number.
  Synchronous: the member count here is small (owner's own words), so no
  queue/worker is used — see CLAUDE.md.
* Birthday SMS — `flask sms send-birthdays`, a Flask CLI command (NOT an
  in-process scheduler: this app can run multiple Gunicorn worker
  processes, and an in-app scheduler running in every worker would send
  the same text several times to the same person). Meant to be invoked
  once a day by an external cron job at 7am:

      0 7 * * * cd /path/to/project && /path/to/venv/bin/flask sms send-birthdays

  (see CLAUDE.md for the full operator note). Idempotent: Member.
  last_birthday_sms_sent_date is checked and set per member, so running
  the command twice on the same day never double-sends.
* Anniversary SMS — `flask sms send-anniversaries`, same shape as
  send-birthdays but for MarriedCouple rows (app/admin_married_couples.py
  is where admins add/edit/delete those). Two separate texts are sent per
  matching couple, one to husband_phone and one to wife_phone. Meant to
  be invoked once a day by an external cron job at 10am:

      0 10 * * * cd /path/to/project && /path/to/venv/bin/flask sms send-anniversaries

  Idempotent the same way: MarriedCouple.last_anniversary_sms_sent_date is
  checked and set per couple (only after both sends are attempted), so
  running the command twice on the same day never double-sends.
"""
import logging
from datetime import date

import click
from flask.cli import AppGroup

from app import db
from app.models import MarriedCouple, Member
from app.site_settings import normalize_phone
from app.vynfy_client import VynfyError, send_sms

log = logging.getLogger(__name__)


# ============ MESSAGE TEXT ============

def welcome_message(member):
    """Short, warm welcome text (well under the ~300-char guidance)."""
    name = (member.full_name or '').strip().split(' ')[0] or 'there'
    return (
        f"Hi {name}, welcome to Triumphant Assemblies of God (TAG)! "
        "You're now registered as a member of our platform. We're glad "
        "to have you in the family - God bless you. - TAG"
    )


def birthday_message(member):
    """Short, warm birthday text (well under the ~300-char guidance)."""
    name = (member.full_name or '').strip().split(' ')[0] or 'there'
    return (
        f"Happy birthday, {name}! The whole TAG family celebrates with "
        "you today. May God bless you with another year of grace, "
        "favour and good health. - Triumphant Assemblies of God"
    )


def anniversary_message(spouse_name, other_spouse_name):
    """Short, warm wedding-anniversary text, addressed to one spouse by
    name and naming their partner (well under the ~300-char guidance)."""
    name = (spouse_name or '').strip().split(' ')[0] or 'there'
    other_first = (other_spouse_name or '').strip().split(' ')[0] or 'your spouse'
    return (
        f"Dear {name}, happy wedding anniversary! The whole TAG family "
        f"celebrates with you and {other_first} today. May God keep "
        "blessing your marriage with more love, unity and grace in the "
        "years ahead. - Triumphant Assemblies of God"
    )


# ============ SENDING ============

def _send(phone_raw, message):
    """Normalise + send one SMS. Returns True on success, False on any
    failure (unusable number, VynfyError, or anything unexpected) — never
    raises, so callers can loop over many members safely."""
    e164 = normalize_phone(phone_raw)
    if not e164:
        return False
    try:
        send_sms(e164, message)
        return True
    except VynfyError as exc:
        log.warning('SMS to a member failed: %s', exc.message)
        return False
    except Exception:  # noqa: BLE001 — must never break the caller
        log.exception('Unexpected error sending SMS')
        return False


def send_welcome_sms(member):
    """Best-effort: never raises, never delays or blocks registration
    (same pattern as app/auth.py::_notify_new_member / notify_church()).
    Call after the member row is committed. Returns True/False; the
    caller doesn't need the result, it's only useful for tests."""
    try:
        if not member or not member.phone:
            return False
        return _send(member.phone, welcome_message(member))
    except Exception:  # noqa: BLE001
        log.exception('send_welcome_sms failed for member %s', getattr(member, 'id', '?'))
        return False


def send_bulk_sms(message, members=None):
    """Send `message` to every active Member with a usable phone number,
    synchronously. Returns {'sent': int, 'skipped': int, 'total': int}.
    `members` lets callers/tests pass an explicit list instead of
    querying every active Member."""
    recipients = members if members is not None else (
        Member.query.filter(Member.is_active_member.is_(True)).all()
    )
    sent = skipped = 0
    for member in recipients:
        if _send(member.phone, message):
            sent += 1
        else:
            skipped += 1
    return {'sent': sent, 'skipped': skipped, 'total': sent + skipped}


# ============ CLI: flask sms send-birthdays ============

sms_cli = AppGroup('sms', help='Send member SMS notifications (Vynfy).')


@sms_cli.command('send-birthdays')
def send_birthdays_command():
    """Send a short birthday text to every active Member whose date of
    birth falls on today's month/day, skipping anyone already sent one
    today. Safe to run more than once on the same day (idempotent)."""
    today = date.today()
    candidates = Member.query.filter(
        Member.is_active_member.is_(True),
        Member.date_of_birth.isnot(None),
        db.extract('month', Member.date_of_birth) == today.month,
        db.extract('day', Member.date_of_birth) == today.day,
    ).all()
    sent = already_sent = failed = 0
    for member in candidates:
        if member.last_birthday_sms_sent_date == today:
            already_sent += 1
            continue
        if _send(member.phone, birthday_message(member)):
            member.last_birthday_sms_sent_date = today
            db.session.commit()
            sent += 1
        else:
            failed += 1
    click.echo(
        f"Birthdays today: {len(candidates)}. Sent {sent}; already sent today "
        f"{already_sent}; failed or no usable phone {failed}."
    )


# ============ CLI: flask sms send-anniversaries ============

@sms_cli.command('send-anniversaries')
def send_anniversaries_command():
    """Send a wedding-anniversary text to both spouses of every
    MarriedCouple whose wedding_date falls on today's month/day, skipping
    any couple already sent one today. Two separate SMS per couple (one
    to husband_phone, one to wife_phone); each is best-effort — a failure
    on one side never blocks the other. Safe to run more than once on the
    same day (idempotent)."""
    today = date.today()
    candidates = MarriedCouple.query.filter(
        db.extract('month', MarriedCouple.wedding_date) == today.month,
        db.extract('day', MarriedCouple.wedding_date) == today.day,
    ).all()
    sent_pairs = already_sent = 0
    husband_failed = wife_failed = 0
    for couple in candidates:
        if couple.last_anniversary_sms_sent_date == today:
            already_sent += 1
            continue
        husband_ok = _send(couple.husband_phone,
                           anniversary_message(couple.husband_name, couple.wife_name))
        wife_ok = _send(couple.wife_phone,
                        anniversary_message(couple.wife_name, couple.husband_name))
        if not husband_ok:
            husband_failed += 1
            log.warning('Anniversary SMS to husband failed for couple %s', couple.id)
        if not wife_ok:
            wife_failed += 1
            log.warning('Anniversary SMS to wife failed for couple %s', couple.id)
        # Best-effort: mark as attempted today regardless of per-side
        # success, so a bad number on one side doesn't retry forever and
        # doesn't block tomorrow's unrelated candidates.
        couple.last_anniversary_sms_sent_date = today
        db.session.commit()
        if husband_ok and wife_ok:
            sent_pairs += 1
    click.echo(
        f"Anniversaries today: {len(candidates)}. Fully sent {sent_pairs}; "
        f"already sent today {already_sent}; husband-side failures "
        f"{husband_failed}; wife-side failures {wife_failed}."
    )
