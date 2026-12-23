"""
Admin dashboard: married couples (People > Married couples).

Pure data entry — the owner's own words were "we'll be giving you the
couples at any time", i.e. an ongoing admin task, not a bulk-SMS compose
flow. Add/edit/delete a couple's names, phone numbers and wedding date;
the automatic anniversary text itself is sent by the separate `flask sms
send-anniversaries` CLI command (app/sms_notifications.py), never from
here. Routes register onto `admin_bp` under the 'married_couples'
section key; imported at the bottom of app/admin.py.

Single-row hard delete is fine (app/models.py::MarriedCouple docstring):
nothing else references a MarriedCouple by foreign key.
"""

from flask import render_template, redirect, url_for, flash
from flask_wtf import FlaskForm
from wtforms import StringField, DateField
from wtforms.validators import DataRequired, Length

from app import db
from app.admin import admin_bp, _paginate
from app.decorators import permission_required
from app.forms import phone_number_validator, wedding_date_validator
from app.models import MarriedCouple
from app.site_settings import normalize_phone
from app.utils import sanitize_text


class MarriedCoupleForm(FlaskForm):
    husband_name = StringField('Husband\'s name', validators=[DataRequired(), Length(max=255)])
    husband_phone = StringField('Husband\'s phone number',
                                 validators=[DataRequired(), phone_number_validator, Length(max=50)])
    wife_name = StringField('Wife\'s name', validators=[DataRequired(), Length(max=255)])
    wife_phone = StringField('Wife\'s phone number',
                              validators=[DataRequired(), phone_number_validator, Length(max=50)])
    wedding_date = DateField('Wedding date', validators=[DataRequired(), wedding_date_validator])


def _apply_form(couple, form):
    couple.husband_name = sanitize_text(form.husband_name.data, single_line=True, max_length=255)
    # phone_number_validator already confirmed these normalize cleanly —
    # store the E.164 form so the SMS sender never has to re-parse
    # whatever punctuation the admin happened to type.
    couple.husband_phone = normalize_phone(form.husband_phone.data) or form.husband_phone.data.strip()
    couple.wife_name = sanitize_text(form.wife_name.data, single_line=True, max_length=255)
    couple.wife_phone = normalize_phone(form.wife_phone.data) or form.wife_phone.data.strip()
    couple.wedding_date = form.wedding_date.data


def _render_form(form, couple):
    return render_template('admin/married_couple_form.html', form=form, couple=couple)


@admin_bp.route('/married-couples')
@permission_required('married_couples')
def married_couples_list():
    pagination = _paginate(MarriedCouple.query.order_by(MarriedCouple.created_at.desc()))
    return render_template('admin/married_couples_list.html',
                            couples=pagination.items, pagination=pagination)


@admin_bp.route('/married-couples/add', methods=['GET', 'POST'])
@permission_required('married_couples')
def married_couple_add():
    form = MarriedCoupleForm()
    if form.validate_on_submit():
        couple = MarriedCouple()
        _apply_form(couple, form)
        db.session.add(couple)
        db.session.commit()
        flash(f'{couple.husband_name} & {couple.wife_name} added.', 'success')
        return redirect(url_for('admin.married_couples_list'))
    return _render_form(form, None)


@admin_bp.route('/married-couples/<int:couple_id>/edit', methods=['GET', 'POST'])
@permission_required('married_couples')
def married_couple_edit(couple_id):
    couple = MarriedCouple.query.get_or_404(couple_id)
    form = MarriedCoupleForm(obj=couple)
    if form.validate_on_submit():
        _apply_form(couple, form)
        db.session.commit()
        flash('Changes saved.', 'success')
        return redirect(url_for('admin.married_couples_list'))
    return _render_form(form, couple)


@admin_bp.route('/married-couples/<int:couple_id>/delete', methods=['POST'])
@permission_required('married_couples')
def married_couple_delete(couple_id):
    couple = MarriedCouple.query.get_or_404(couple_id)  # single row, nothing references it
    names = f'{couple.husband_name} & {couple.wife_name}'
    db.session.delete(couple)
    db.session.commit()
    flash(f'{names} removed.', 'success')
    return redirect(url_for('admin.married_couples_list'))
