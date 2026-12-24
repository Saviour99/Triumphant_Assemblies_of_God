"""
Member-facing authentication blueprint: register / login / logout /
profile / password reset for the public site.
"""

import os
import uuid

from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app
from flask_login import login_user, logout_user, current_user
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from app import db, limiter
from app.decorators import member_required
from app.email_utils import send_password_reset
from app.media import optimise_new_image
from app.forms import (
    MemberRegisterForm, MemberLoginForm,
    MemberForgotPasswordForm, MemberResetPasswordForm, MemberAvatarForm, MemberProfileForm
)
from app.ministries import get_published_ministries
from app.models import Member, Giving, Ministry
from app.site_settings import normalize_phone
from app.member_codes import commit_new_member
from app.security import (
    safe_next_url, external_url, password_fingerprint, fingerprints_match,
    burn_password_check, bind_session_to_password
)
from app.utils import sanitize_text, is_valid_image_file, smart_name_case

auth_bp = Blueprint('auth', __name__, url_prefix='/members')

RESET_SALT = 'member-password-reset'
RESET_TOKEN_MAX_AGE = 1800  # seconds (30 minutes)


def _serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'])


def _remove_old_avatar(relative_path):
    """Delete a previously uploaded avatar under static/uploads/avatars/.
    Refuses anything outside that folder (defence against a tampered path)."""
    if not relative_path or not relative_path.startswith('uploads/avatars/'):
        return
    avatars_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], 'avatars'))
    target = os.path.realpath(os.path.join(current_app.static_folder, relative_path))
    if os.path.dirname(target) != avatars_dir:
        return
    try:
        os.remove(target)
    except OSError:
        pass


def _notify_new_member(member):
    """Best-effort alert to the church inbox (MAIL_NOTIFY_TO) for a new
    website registration. Goes to the church, so the member's own name /
    email are fine here. Sent from a background thread by notify_church();
    never raises, never delays or changes the registration response."""
    try:
        from datetime import datetime, timezone
        from app.email_utils import notify_church
        details = [('Name', member.full_name or '-')]
        code = getattr(member, 'member_code', None)
        if code:
            details.append(('Member ID', code))
        details += [
            ('Email', member.email or '-'),
            ('Phone', member.phone or '-'),
            ('Registered', datetime.now(timezone.utc).strftime('%d %b %Y, %H:%M UTC')),
        ]
        return notify_church(
            'New member registration', 'New member registered', details,
            paragraphs=['Someone created a member account on the church website.'],
            cta_label='View member profile',
            cta_url=external_url('admin.member_profile', member_id=member.id),
            category='member_registered',
        )
    except Exception as exc:  # noqa: BLE001
        current_app.logger.error(f'new member alert failed: {type(exc).__name__}')
        return None


def _send_welcome_sms(member):
    """Best-effort welcome text, sent synchronously (the HTTP call to
    Vynfy has its own short timeout, see app/vynfy_client.py). Never
    raises and never blocks/breaks registration: a failure here is only
    logged, exactly like _notify_new_member above. Skips silently if the
    member has no phone number (app.sms_notifications.send_welcome_sms)."""
    try:
        from app.sms_notifications import send_welcome_sms
        send_welcome_sms(member)
    except Exception as exc:  # noqa: BLE001
        current_app.logger.error(f'welcome SMS failed: {type(exc).__name__}')


@auth_bp.route('/register', methods=['GET', 'POST'])
@limiter.limit('5 per hour', methods=['POST'])
def register():
    # Only redirect if they're already logged in as a Member: an
    # authenticated Admin/Developer browsing the public site should still
    # be able to view this page instead of being bounced to a 403.
    if current_user.is_authenticated and isinstance(current_user, Member):
        return redirect(url_for('auth.profile'))

    form = MemberRegisterForm()
    form.ministry.choices = [('', "No preference, I'll decide later")] + [
        (m['slug'], m['name']) for m in get_published_ministries()
    ]
    if form.validate_on_submit():
        email = form.email.data.lower().strip()
        if not Member.query.filter_by(email=email).first():
            ministry_id = None
            if form.ministry.data:
                ministry = Ministry.query.filter_by(slug=form.ministry.data, is_published=True).first()
                ministry_id = ministry.id if ministry else None
            member = Member(
                full_name=smart_name_case(sanitize_text(form.full_name.data, single_line=True)),
                email=email,
                # phone_number_validator already confirmed this normalizes cleanly,
                # so store the E.164 form, same convention as MarriedCoupleForm.
                phone=normalize_phone(form.phone.data) or sanitize_text(form.phone.data, single_line=True, max_length=50),
                date_of_birth=form.date_of_birth.data,
                ministry_id=ministry_id
            )
            member.set_password(form.password.data)
            db.session.add(member)
            try:
                commit_new_member(member)  # Member ID assigned on insert (app/member_codes.py)
            except IntegrityError:
                # Two submissions for the same email raced past the check
                # above: the DB's UNIQUE constraint on members.email is
                # the real guardrail (same reasoning as devotion_add's
                # UNIQUE-on-devotion_date race). Whoever loses the race
                # falls through to the same generic flash below, never a
                # 500, and the response still can't be used to tell
                # whether the email was already registered.
                db.session.rollback()
            else:
                _notify_new_member(member)  # background alert to MAIL_NOTIFY_TO; never raises
                _send_welcome_sms(member)  # best-effort; never raises or blocks registration
        # Same response whether or not the email was already registered, so
        # the form can't be used to discover who has an account.
        flash('Registration received. Please log in. If you already had an account '
              'with this email, use "Forgot password" to regain access.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('auth/register.html', form=form)


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit('10 per minute;50 per hour', methods=['POST'])
def login():
    if current_user.is_authenticated and isinstance(current_user, Member):
        return redirect(url_for('auth.profile'))

    form = MemberLoginForm()
    if form.validate_on_submit():
        member = Member.query.filter_by(email=form.email.data.lower().strip()).first()
        if member is None:
            burn_password_check(form.password.data)  # equalise timing
        elif member.check_password(form.password.data):
            if not member.is_active_member:
                flash('This account has been deactivated. Contact the church office.', 'danger')
                return render_template('auth/login.html', form=form)
            login_user(member)
            bind_session_to_password(member)
            next_url = safe_next_url(request.args.get('next'))
            return redirect(next_url or url_for('auth.profile'))
        flash('Invalid email or password.', 'danger')

    return render_template('auth/login.html', form=form)


@auth_bp.route('/logout', methods=['POST'])
def logout():
    # POST-only (CSRF-protected by Flask-WTF's global CSRFProtect) so a
    # third-party page can't log members out with an <img src=...>.
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('main.index'))


@auth_bp.route('/profile', methods=['GET', 'POST'])
@member_required
def profile():
    form = MemberAvatarForm()
    details_form = MemberProfileForm(obj=current_user)
    submitted = request.form.get('form_name') if request.method == 'POST' else None

    if submitted == 'details':
        if details_form.validate_on_submit():
            current_user.date_of_birth = details_form.date_of_birth.data
            db.session.commit()
            flash('Profile details updated.', 'success')
        else:
            for errors in details_form.errors.values():
                for err in errors:
                    flash(err, 'danger')
        return redirect(url_for('auth.profile'))

    # Anything that isn't explicitly the details form is treated as the
    # avatar form, same as before this route also handled 'details':
    # keeps old clients/tests that post the avatar form without a
    # form_name field working unchanged.
    if form.validate_on_submit():
        if form.avatar.data:
            if not is_valid_image_file(form.avatar.data):
                flash('That file does not look like a valid image.', 'danger')
                return redirect(url_for('auth.profile'))

            filename = secure_filename(form.avatar.data.filename)
            stored_name = f"{uuid.uuid4().hex}_{filename}"
            dest_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], 'avatars')
            os.makedirs(dest_dir, exist_ok=True)
            form.avatar.data.save(os.path.join(dest_dir, stored_name))
            previous = current_user.avatar_filename
            current_user.avatar_filename = optimise_new_image(
                os.path.join(dest_dir, stored_name), f"uploads/avatars/{stored_name}",
                max_px=current_app.config.get('MEDIA_AVATAR_MAX_PX'))
            db.session.commit()
            _remove_old_avatar(previous)
            flash('Profile photo updated.', 'success')
        return redirect(url_for('auth.profile'))
    elif request.method == 'POST' and form.errors:
        for errors in form.errors.values():
            for err in errors:
                flash(err, 'danger')
        return redirect(url_for('auth.profile'))

    page = request.args.get('page', 1, type=int)
    pagination = current_user.donations.order_by(Giving.created_at.desc()).paginate(
        page=page, per_page=10, error_out=False
    )
    return render_template(
        'auth/profile.html', member=current_user, form=form, details_form=details_form,
        pagination=pagination, donations=pagination.items
    )


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit('5 per hour', methods=['POST'])
def forgot_password():
    form = MemberForgotPasswordForm()
    if form.validate_on_submit():
        member = Member.query.filter_by(email=form.email.data.lower().strip()).first()
        if member and member.is_active_member:
            # The token carries a fingerprint of the current password hash,
            # so it stops working as soon as the password is changed (single
            # use), see reset_password().
            token = _serializer().dumps(
                {'member_id': member.id, 'fp': password_fingerprint(member.password_hash)},
                salt=RESET_SALT
            )
            # Built from SITE_URL, never the request's Host header.
            reset_url = external_url('auth.reset_password', token=token)
            # Result deliberately ignored: the response is identical
            # whether or not the email went out (no enumeration).
            send_password_reset(
                member.email, reset_url, RESET_TOKEN_MAX_AGE // 60,
                audience='member', key_parts=(token,),
            )
        flash('If that email is registered, a reset link has been sent.', 'info')
        return redirect(url_for('auth.login'))
    return render_template('auth/forgot_password.html', form=form)


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@limiter.limit('10 per hour', methods=['POST'])
def reset_password(token):
    try:
        data = _serializer().loads(token, salt=RESET_SALT, max_age=RESET_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        flash('That reset link is invalid or has expired.', 'danger')
        return redirect(url_for('auth.forgot_password'))

    member = db.session.get(Member, data.get('member_id')) if isinstance(data, dict) else None
    if not member or not fingerprints_match(data.get('fp'), member.password_hash):
        flash('That reset link is invalid or has already been used.', 'danger')
        return redirect(url_for('auth.forgot_password'))

    form = MemberResetPasswordForm()
    if form.validate_on_submit():
        member.set_password(form.password.data)
        db.session.commit()
        flash('Your password has been reset. Please log in.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('auth/reset_password.html', form=form)
