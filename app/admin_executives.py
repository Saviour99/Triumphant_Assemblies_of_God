"""
Admin dashboard: church executives manager (About page profiles).

Routes register onto `admin_bp` under the 'executives' section key
(developer + pastor always; role 'admin' per its saved sections). Imported
at the bottom of app/admin.py. Each executive is only a picture, full name
and role/position; no executive is ever seeded by code.
"""

from flask import render_template, redirect, url_for, flash
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileSize
from wtforms import StringField, BooleanField, IntegerField
from wtforms.validators import DataRequired, Length, Optional, NumberRange

from app import db
from app.admin import admin_bp
from app.decorators import permission_required
from app.models import ChurchExecutive
from app.utils import sanitize_text, is_valid_photo_file
from app.executives import (
    PHOTO_EXTENSIONS, PHOTO_MAX_BYTES, save_executive_photo, remove_executive_photo,
    clear_executives_cache,
)


class ExecutiveForm(FlaskForm):
    full_name = StringField('Full name', validators=[DataRequired(), Length(max=255)])
    role_title = StringField('Role / position', validators=[DataRequired(), Length(max=255)])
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
    return (ChurchExecutive.query
            .order_by(ChurchExecutive.display_order.asc(), ChurchExecutive.id.asc())
            .all())


def _apply_form(executive, form):
    executive.full_name = sanitize_text(form.full_name.data, single_line=True, max_length=255)
    executive.role_title = sanitize_text(form.role_title.data, single_line=True, max_length=255)
    executive.display_order = form.display_order.data or 0
    executive.is_published = bool(form.is_published.data)


def _render_form(form, executive):
    return render_template('admin/executive_form.html', form=form, executive=executive)


@admin_bp.route('/executives')
@permission_required('executives')
def executives_list():
    return render_template('admin/executives_list.html', executives=_ordered())


@admin_bp.route('/executives/add', methods=['GET', 'POST'])
@permission_required('executives')
def executive_add():
    form = ExecutiveForm()
    if not form.is_submitted():
        # Default new entries to the end of the list.
        last = ChurchExecutive.query.order_by(ChurchExecutive.display_order.desc()).first()
        form.display_order.data = (last.display_order + 1) if last else 1
    if form.validate_on_submit():
        executive = ChurchExecutive()
        if form.photo.data:
            if not is_valid_photo_file(form.photo.data):
                flash('That file does not look like a JPG, PNG or WebP photo.', 'danger')
                return _render_form(form, None)
            executive.photo_filename = save_executive_photo(form.photo.data)
        _apply_form(executive, form)
        if not executive.full_name or not executive.role_title:
            remove_executive_photo(executive.photo_filename)
            flash('Enter a full name and a role.', 'danger')
            return _render_form(form, None)
        db.session.add(executive)
        db.session.commit()
        clear_executives_cache()
        flash(f'{executive.full_name} added.', 'success')
        return redirect(url_for('admin.executives_list'))
    return _render_form(form, None)


@admin_bp.route('/executives/<int:executive_id>/edit', methods=['GET', 'POST'])
@permission_required('executives')
def executive_edit(executive_id):
    executive = ChurchExecutive.query.get_or_404(executive_id)
    form = ExecutiveForm(obj=executive)
    if form.validate_on_submit():
        old_photo = executive.photo_filename
        new_photo = None
        if form.photo.data:
            if not is_valid_photo_file(form.photo.data):
                flash('That file does not look like a JPG, PNG or WebP photo.', 'danger')
                return _render_form(form, executive)
            new_photo = save_executive_photo(form.photo.data)
            executive.photo_filename = new_photo
        elif form.remove_photo.data and old_photo:
            executive.photo_filename = None
        _apply_form(executive, form)
        if not executive.full_name or not executive.role_title:
            db.session.rollback()
            remove_executive_photo(new_photo)
            flash('Enter a full name and a role.', 'danger')
            return _render_form(form, executive)
        db.session.commit()
        if old_photo and old_photo != executive.photo_filename:
            remove_executive_photo(old_photo)
        clear_executives_cache()
        flash('Changes saved.', 'success')
        return redirect(url_for('admin.executives_list'))
    return _render_form(form, executive)


@admin_bp.route('/executives/<int:executive_id>/move/<direction>', methods=['POST'])
@permission_required('executives')
def executive_move(executive_id, direction):
    """Up/down buttons: renumber the list 1..n in its current order, then
    swap this row with its neighbour. A handful of rows, so this is cheap
    and leaves no duplicate order numbers behind."""
    if direction not in ('up', 'down'):
        return redirect(url_for('admin.executives_list'))
    rows = _ordered()
    index = next((i for i, r in enumerate(rows) if r.id == executive_id), None)
    if index is None:
        flash('That executive no longer exists.', 'warning')
        return redirect(url_for('admin.executives_list'))
    other = index - 1 if direction == 'up' else index + 1
    if 0 <= other < len(rows):
        rows[index], rows[other] = rows[other], rows[index]
        for position, row in enumerate(rows, start=1):
            if row.display_order != position:
                row.display_order = position
        db.session.commit()
        clear_executives_cache()
    return redirect(url_for('admin.executives_list'))


@admin_bp.route('/executives/<int:executive_id>/delete', methods=['POST'])
@permission_required('executives')
def executive_delete(executive_id):
    executive = ChurchExecutive.query.get_or_404(executive_id)  # single row, nothing references it
    photo = executive.photo_filename
    name = executive.full_name
    db.session.delete(executive)
    db.session.commit()
    remove_executive_photo(photo)
    clear_executives_cache()
    flash(f'{name} removed.', 'success')
    return redirect(url_for('admin.executives_list'))
