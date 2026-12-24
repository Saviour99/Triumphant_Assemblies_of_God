"""
Admin dashboard: "Our leadership team" manager (About page board).

Routes register onto `admin_bp`, restricted to developer + pastor only
(LEADERSHIP_ROLES below; never a grantable 'admin' section, same pattern
as app/admin_site_settings.py). Imported at the bottom of app/admin.py.
"""

from flask import render_template, redirect, url_for, flash
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileSize
from wtforms import StringField, TextAreaField, BooleanField, IntegerField
from wtforms.validators import DataRequired, Length, Optional, NumberRange, Email

from app import db
from app.admin import admin_bp
from app.decorators import roles_required
from app.models import LeadershipMember
from app.utils import sanitize_text, is_valid_photo_file
from app.leadership import (
    PHOTO_EXTENSIONS, PHOTO_MAX_BYTES, save_leadership_photo, remove_leadership_photo,
    clear_leadership_cache,
)

LEADERSHIP_ROLES = ('developer', 'pastor')
BIO_MAX = 4000
TAGS_MAX = 1000
SCRIPTURE_MAX = 1000


class LeadershipForm(FlaskForm):
    full_name = StringField('Full name', validators=[DataRequired(), Length(max=255)])
    role_pill = StringField('Role pill', validators=[DataRequired(), Length(max=255)])
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    tags = TextAreaField('Tags (one per line)', validators=[Optional(), Length(max=TAGS_MAX)])
    bio = TextAreaField('Bio', validators=[
        DataRequired(message='Enter a short bio.'), Length(max=BIO_MAX)])
    scripture_text = TextAreaField('Scripture quote', validators=[Optional(), Length(max=SCRIPTURE_MAX)])
    scripture_citation = StringField('Scripture citation', validators=[Optional(), Length(max=255)])
    contact_email = StringField('Contact email', validators=[Optional(), Email(), Length(max=255)])
    display_order = IntegerField('Display order', default=0,
                                 validators=[Optional(), NumberRange(min=0, max=9999)])
    photo = FileField('Photo', validators=[
        Optional(),
        FileAllowed(PHOTO_EXTENSIONS, 'Photos only: JPG, PNG or WebP.'),
        FileSize(max_size=PHOTO_MAX_BYTES, message='Photo must be 3 MB or smaller.'),
    ])
    remove_photo = BooleanField('Remove current photo')
    is_published = BooleanField('Show on the About page', default=True)


def _ordered():
    return (LeadershipMember.query
            .order_by(LeadershipMember.display_order.asc(), LeadershipMember.id.asc())
            .all())


def _apply_form(member, form):
    member.full_name = sanitize_text(form.full_name.data, single_line=True, max_length=255)
    member.role_pill = sanitize_text(form.role_pill.data, single_line=True, max_length=255)
    member.title = sanitize_text(form.title.data, single_line=True, max_length=255)
    member.tags = sanitize_text(form.tags.data, max_length=TAGS_MAX) or None
    member.bio = sanitize_text(form.bio.data, max_length=BIO_MAX)
    member.scripture_text = sanitize_text(form.scripture_text.data, max_length=SCRIPTURE_MAX) or None
    member.scripture_citation = sanitize_text(form.scripture_citation.data, single_line=True,
                                              max_length=255) or None
    member.contact_email = sanitize_text(form.contact_email.data, single_line=True,
                                         max_length=255) or None
    member.display_order = form.display_order.data or 0
    member.is_published = bool(form.is_published.data)


def _render_form(form, member):
    return render_template('admin/leadership_form.html', form=form, member=member)


@admin_bp.route('/leadership')
@roles_required(*LEADERSHIP_ROLES)
def leadership_list():
    return render_template('admin/leadership_list.html', members=_ordered())


@admin_bp.route('/leadership/add', methods=['GET', 'POST'])
@roles_required(*LEADERSHIP_ROLES)
def leadership_add():
    form = LeadershipForm()
    if not form.is_submitted():
        # Default new entries to the end of the list.
        last = LeadershipMember.query.order_by(LeadershipMember.display_order.desc()).first()
        form.display_order.data = (last.display_order + 1) if last else 1
    if form.validate_on_submit():
        member = LeadershipMember()
        if form.photo.data:
            if not is_valid_photo_file(form.photo.data):
                flash('That file does not look like a JPG, PNG or WebP photo.', 'danger')
                return _render_form(form, None)
            member.photo_filename = save_leadership_photo(form.photo.data)
        _apply_form(member, form)
        if not member.full_name or not member.role_pill or not member.title or not member.bio:
            remove_leadership_photo(member.photo_filename)
            flash('Enter a full name, role pill, title and bio.', 'danger')
            return _render_form(form, None)
        db.session.add(member)
        db.session.commit()
        clear_leadership_cache()
        flash(f'{member.full_name} added.', 'success')
        return redirect(url_for('admin.leadership_list'))
    return _render_form(form, None)


@admin_bp.route('/leadership/<int:member_id>/edit', methods=['GET', 'POST'])
@roles_required(*LEADERSHIP_ROLES)
def leadership_edit(member_id):
    member = LeadershipMember.query.get_or_404(member_id)
    form = LeadershipForm(obj=member)
    if form.validate_on_submit():
        old_photo = member.photo_filename
        new_photo = None
        if form.photo.data:
            if not is_valid_photo_file(form.photo.data):
                flash('That file does not look like a JPG, PNG or WebP photo.', 'danger')
                return _render_form(form, member)
            new_photo = save_leadership_photo(form.photo.data)
            member.photo_filename = new_photo
        elif form.remove_photo.data and old_photo:
            member.photo_filename = None
        _apply_form(member, form)
        if not member.full_name or not member.role_pill or not member.title or not member.bio:
            db.session.rollback()
            remove_leadership_photo(new_photo)
            flash('Enter a full name, role pill, title and bio.', 'danger')
            return _render_form(form, member)
        db.session.commit()
        if old_photo and old_photo != member.photo_filename:
            remove_leadership_photo(old_photo)
        clear_leadership_cache()
        flash('Changes saved.', 'success')
        return redirect(url_for('admin.leadership_list'))
    return _render_form(form, member)


@admin_bp.route('/leadership/<int:member_id>/move/<direction>', methods=['POST'])
@roles_required(*LEADERSHIP_ROLES)
def leadership_move(member_id, direction):
    """Up/down buttons: renumber the list 1..n in its current order, then
    swap this row with its neighbour. A handful of rows, so this is cheap
    and leaves no duplicate order numbers behind."""
    if direction not in ('up', 'down'):
        return redirect(url_for('admin.leadership_list'))
    rows = _ordered()
    index = next((i for i, r in enumerate(rows) if r.id == member_id), None)
    if index is None:
        flash('That leader no longer exists.', 'warning')
        return redirect(url_for('admin.leadership_list'))
    other = index - 1 if direction == 'up' else index + 1
    if 0 <= other < len(rows):
        rows[index], rows[other] = rows[other], rows[index]
        for position, row in enumerate(rows, start=1):
            if row.display_order != position:
                row.display_order = position
        db.session.commit()
        clear_leadership_cache()
    return redirect(url_for('admin.leadership_list'))


@admin_bp.route('/leadership/<int:member_id>/delete', methods=['POST'])
@roles_required(*LEADERSHIP_ROLES)
def leadership_delete(member_id):
    member = LeadershipMember.query.get_or_404(member_id)  # single row, nothing references it
    photo = member.photo_filename
    name = member.full_name
    db.session.delete(member)
    db.session.commit()
    remove_leadership_photo(photo)
    clear_leadership_cache()
    flash(f'{name} removed.', 'success')
    return redirect(url_for('admin.leadership_list'))
