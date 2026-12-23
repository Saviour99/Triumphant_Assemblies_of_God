"""
Admin dashboard: church ministries manager (public /ministries page +
/ministries/<slug> "know more" detail pages).

Routes register onto `admin_bp` under the 'ministries' section key
(developer + pastor always; role 'admin' per its saved sections). Imported
at the bottom of app/admin.py. slug is auto-generated from the name when
left blank (app/ministries.py::unique_slug) and always kept unique.
"""

from flask import render_template, redirect, url_for, flash
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileSize
from wtforms import StringField, TextAreaField, BooleanField, IntegerField
from wtforms.validators import DataRequired, Length, Optional, NumberRange

from app import db
from app.admin import admin_bp
from app.decorators import permission_required
from app.models import Ministry, VolunteerApplication, Member
from app.utils import sanitize_text, is_valid_image_file
from app.ministries import (
    IMAGE_EXTENSIONS, IMAGE_MAX_BYTES, unique_slug, save_ministry_image,
    remove_ministry_image, clear_ministries_cache,
)

SHORT_DESCRIPTION_MAX = 500
DETAIL_CONTENT_MAX = 8000


class MinistryForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(max=255)])
    slug = StringField('URL slug', validators=[Optional(), Length(max=255)])
    short_description = TextAreaField('Short description', validators=[
        DataRequired(message='Enter a short description for the ministries listing.'),
        Length(max=SHORT_DESCRIPTION_MAX)])
    detail_content = TextAreaField('Detail content', validators=[
        Optional(), Length(max=DETAIL_CONTENT_MAX)])
    icon = StringField('Icon', validators=[Optional(), Length(max=100)])
    display_order = IntegerField('Display order', default=0,
                                 validators=[Optional(), NumberRange(min=0, max=9999)])
    image = FileField('Image', validators=[
        Optional(),
        FileAllowed(IMAGE_EXTENSIONS, 'Images only: JPG, PNG or GIF.'),
        FileSize(max_size=IMAGE_MAX_BYTES, message='Image must be 2 MB or smaller.'),
    ])
    remove_image = BooleanField('Remove current image')
    is_published = BooleanField('Show on the public website', default=True)


def _ordered():
    return (Ministry.query
            .order_by(Ministry.display_order.asc(), Ministry.id.asc())
            .all())


def _apply_form(ministry, form, exclude_id=None):
    ministry.name = sanitize_text(form.name.data, single_line=True, max_length=255)
    ministry.slug = unique_slug(ministry.name, form.slug.data, exclude_id=exclude_id)
    ministry.short_description = sanitize_text(form.short_description.data, single_line=True,
                                               max_length=SHORT_DESCRIPTION_MAX)
    ministry.detail_content = sanitize_text(form.detail_content.data,
                                            max_length=DETAIL_CONTENT_MAX) or None
    ministry.icon = sanitize_text(form.icon.data, single_line=True, max_length=100) or None
    ministry.display_order = form.display_order.data or 0
    ministry.is_published = bool(form.is_published.data)


def _render_form(form, ministry):
    return render_template('admin/ministry_form.html', form=form, ministry=ministry)


@admin_bp.route('/ministries')
@permission_required('ministries')
def ministries_list():
    ministries = _ordered()
    # Active members who picked this ministry at registration (Member.
    # ministry_id) — shown as a roster link per row so an admin can see
    # who to reach out to without leaving this page.
    member_counts = {}
    if ministries:
        rows = (db.session.query(Member.ministry_id, db.func.count(Member.id))
                .filter(Member.ministry_id.isnot(None), Member.is_active_member.is_(True))
                .group_by(Member.ministry_id).all())
        member_counts = dict(rows)
    return render_template('admin/ministries_list.html', ministries=ministries, member_counts=member_counts)


@admin_bp.route('/ministries/<int:ministry_id>/members')
@permission_required('ministries')
def ministry_members(ministry_id):
    ministry = Ministry.query.get_or_404(ministry_id)
    members = (Member.query.filter_by(ministry_id=ministry.id, is_active_member=True)
               .order_by(Member.full_name.asc()).all())
    return render_template('admin/ministry_members.html', ministry=ministry, members=members)


@admin_bp.route('/ministries/add', methods=['GET', 'POST'])
@permission_required('ministries')
def ministry_add():
    form = MinistryForm()
    if not form.is_submitted():
        # Default new entries to the end of the list.
        last = Ministry.query.order_by(Ministry.display_order.desc()).first()
        form.display_order.data = (last.display_order + 1) if last else 1
    if form.validate_on_submit():
        ministry = Ministry()
        if form.image.data:
            if not is_valid_image_file(form.image.data):
                flash('That file does not look like a valid image.', 'danger')
                return _render_form(form, None)
            ministry.image_filename = save_ministry_image(form.image.data)
        _apply_form(ministry, form)
        if not ministry.name or not ministry.short_description:
            remove_ministry_image(ministry.image_filename)
            flash('Enter a name and a short description.', 'danger')
            return _render_form(form, None)
        db.session.add(ministry)
        db.session.commit()
        clear_ministries_cache()
        flash(f'{ministry.name} added.', 'success')
        return redirect(url_for('admin.ministries_list'))
    return _render_form(form, None)


@admin_bp.route('/ministries/<int:ministry_id>/edit', methods=['GET', 'POST'])
@permission_required('ministries')
def ministry_edit(ministry_id):
    ministry = Ministry.query.get_or_404(ministry_id)
    form = MinistryForm(obj=ministry)
    if form.validate_on_submit():
        old_image = ministry.image_filename
        new_image = None
        if form.image.data:
            if not is_valid_image_file(form.image.data):
                flash('That file does not look like a valid image.', 'danger')
                return _render_form(form, ministry)
            new_image = save_ministry_image(form.image.data)
            ministry.image_filename = new_image
        elif form.remove_image.data and old_image:
            ministry.image_filename = None
        _apply_form(ministry, form, exclude_id=ministry.id)
        if not ministry.name or not ministry.short_description:
            db.session.rollback()
            remove_ministry_image(new_image)
            flash('Enter a name and a short description.', 'danger')
            return _render_form(form, ministry)
        db.session.commit()
        if old_image and old_image != ministry.image_filename:
            remove_ministry_image(old_image)
        clear_ministries_cache()
        flash('Changes saved.', 'success')
        return redirect(url_for('admin.ministries_list'))
    return _render_form(form, ministry)


@admin_bp.route('/ministries/<int:ministry_id>/move/<direction>', methods=['POST'])
@permission_required('ministries')
def ministry_move(ministry_id, direction):
    """Up/down buttons: renumber the list 1..n in its current order, then
    swap this row with its neighbour (same approach as executive_move)."""
    if direction not in ('up', 'down'):
        return redirect(url_for('admin.ministries_list'))
    rows = _ordered()
    index = next((i for i, r in enumerate(rows) if r.id == ministry_id), None)
    if index is None:
        flash('That ministry no longer exists.', 'warning')
        return redirect(url_for('admin.ministries_list'))
    other = index - 1 if direction == 'up' else index + 1
    if 0 <= other < len(rows):
        rows[index], rows[other] = rows[other], rows[index]
        for position, row in enumerate(rows, start=1):
            if row.display_order != position:
                row.display_order = position
        db.session.commit()
        clear_ministries_cache()
    return redirect(url_for('admin.ministries_list'))


@admin_bp.route('/ministries/<int:ministry_id>/delete', methods=['POST'])
@permission_required('ministries')
def ministry_delete(ministry_id):
    ministry = Ministry.query.get_or_404(ministry_id)  # single row; delete is still safe below
    image = ministry.image_filename
    name = ministry.name
    # VolunteerApplication.ministry_id references this row (ON DELETE SET
    # NULL in init_db.py); explicitly null it here too rather than relying
    # only on the DB constraint, since not every backend enforces FK
    # actions the same way (e.g. SQLite in tests, unless PRAGMA
    # foreign_keys is on). A plain UPDATE, never a delete of those rows.
    VolunteerApplication.query.filter_by(ministry_id=ministry.id).update(
        {'ministry_id': None}, synchronize_session=False)
    db.session.delete(ministry)
    db.session.commit()
    remove_ministry_image(image)
    clear_ministries_cache()
    flash(f'{name} removed.', 'success')
    return redirect(url_for('admin.ministries_list'))
