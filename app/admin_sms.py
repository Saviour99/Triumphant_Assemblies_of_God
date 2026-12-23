"""
Admin > Bulk SMS: write a short text message and send it to every Member
with a usable phone number, over Vynfy (app/vynfy_client.py::send_sms via
app/sms_notifications.py::send_bulk_sms).

Compose -> confirm -> send, the same two-step shape as the newsletter send
flow (app/admin_newsletter.py), but far simpler: this feature has no
draft/history model from the owner, just "write it, confirm, send" — so
the composed message is held in the session between the compose and
confirm steps and cleared once it's sent (or if the admin navigates away
and starts over).

Routes live on the existing `admin_bp` (imported at the bottom of
app/admin.py), so URLs are /admin/sms/...
"""
from flask import flash, redirect, render_template, request, session, url_for
from flask_wtf import FlaskForm
from wtforms import TextAreaField
from wtforms.validators import DataRequired, Length

from app.admin import admin_bp
from app.decorators import admin_required, permission_required
from app.models import Member
from app.site_settings import normalize_phone
from app.sms_notifications import send_bulk_sms
from app.utils import sanitize_text
from app.vynfy_client import is_enabled as vynfy_is_enabled

SESSION_KEY = 'pending_bulk_sms'
# Generous, not a hard SMS limit — a single text segment is ~160 chars;
# the compose page just shows a running count, it never blocks a longer
# message (multi-segment SMS is fine, per the owner).
BODY_MAX = 1000


class BulkSmsForm(FlaskForm):
    message = TextAreaField('Message', validators=[DataRequired(), Length(max=BODY_MAX)])


def _recipient_count():
    """How many active Members have a phone number that normalizes to a
    usable number — the same check send_bulk_sms makes, shown up front on
    the compose/confirm pages so the admin knows who this will reach."""
    members = Member.query.filter(Member.is_active_member.is_(True)).all()
    return sum(1 for m in members if normalize_phone(m.phone))


@admin_bp.route('/sms', methods=['GET', 'POST'])
@admin_required
@permission_required('sms_broadcast')
def sms_compose():
    form = BulkSmsForm()
    if form.validate_on_submit():
        session[SESSION_KEY] = sanitize_text(form.message.data, max_length=BODY_MAX)
        return redirect(url_for('admin.sms_confirm'))
    return render_template(
        'admin/sms_compose.html', form=form, body_max=BODY_MAX,
        recipient_count=_recipient_count(), vynfy_enabled=vynfy_is_enabled(),
    )


@admin_bp.route('/sms/confirm')
@admin_required
@permission_required('sms_broadcast')
def sms_confirm():
    message = session.get(SESSION_KEY)
    if not message:
        flash('Write a message first.', 'warning')
        return redirect(url_for('admin.sms_compose'))
    return render_template(
        'admin/sms_confirm.html', message=message,
        recipient_count=_recipient_count(), vynfy_enabled=vynfy_is_enabled(),
    )


@admin_bp.route('/sms/send', methods=['POST'])
@admin_required
@permission_required('sms_broadcast')
def sms_send():
    message = session.get(SESSION_KEY)
    if not message:
        flash('Write a message first.', 'warning')
        return redirect(url_for('admin.sms_compose'))
    if request.form.get('confirm') != 'yes':
        flash('Tick the confirmation box to send the message.', 'warning')
        return redirect(url_for('admin.sms_confirm'))
    if not vynfy_is_enabled():
        flash("Vynfy isn't configured yet, so SMS can't be sent. Ask the "
              "developer to add a Vynfy API key under Integrations.", 'warning')
        return redirect(url_for('admin.sms_confirm'))

    session.pop(SESSION_KEY, None)
    result = send_bulk_sms(message)
    flash(
        f"Message sent to {result['sent']} member(s); skipped {result['skipped']} "
        f"with no usable phone number (out of {result['total']} active members checked).",
        'success' if result['sent'] else 'warning',
    )
    return redirect(url_for('admin.sms_compose'))
