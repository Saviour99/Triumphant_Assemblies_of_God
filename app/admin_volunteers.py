"""
Admin dashboard: volunteer applications (People > Volunteer applications).

Read-only view of what the public /volunteer form collects, plus a simple
triage status (new -> contacted -> archived, or back) — same shape as
Testimony moderation in app/admin_manage.py, just without the
approve/reject content-visibility angle (nothing here is ever shown on
the public site). The applicant's own data (name, email, phone, ministry,
availability note, message) is never editable here, only the status.

Routes register onto `admin_bp` under the 'volunteer_applications'
section key; imported at the bottom of app/admin.py.

Single-row hard delete is fine (app/models.py::VolunteerApplication
docstring): nothing else references a VolunteerApplication by foreign key.
"""

from flask import render_template, redirect, url_for, flash, request

from app import db
from app.admin import admin_bp, _paginate
from app.decorators import permission_required
from app.models import VolunteerApplication, VOLUNTEER_APPLICATION_STATUSES


@admin_bp.route('/volunteer-applications')
@permission_required('volunteer_applications')
def volunteer_applications_list():
    status_filter = request.args.get('status', '')
    if status_filter not in VOLUNTEER_APPLICATION_STATUSES:
        status_filter = ''
    query = VolunteerApplication.query
    if status_filter:
        query = query.filter_by(status=status_filter)
    pagination = _paginate(query.order_by(VolunteerApplication.created_at.desc()))
    counts = {s: VolunteerApplication.query.filter_by(status=s).count() for s in VOLUNTEER_APPLICATION_STATUSES}
    return render_template('admin/volunteer_applications_list.html',
                           applications=pagination.items, pagination=pagination,
                           status_filter=status_filter, counts=counts)


def _set_volunteer_status(application_id, new_status, message):
    application = VolunteerApplication.query.get_or_404(application_id)
    application.status = new_status
    db.session.commit()
    flash(message.format(name=application.full_name), 'success')
    back_status = request.form.get('back_status', '')
    if back_status in VOLUNTEER_APPLICATION_STATUSES:
        return redirect(url_for('admin.volunteer_applications_list', status=back_status))
    return redirect(url_for('admin.volunteer_applications_list'))


@admin_bp.route('/volunteer-applications/<int:application_id>/contacted', methods=['POST'])
@permission_required('volunteer_applications')
def volunteer_application_contacted(application_id):
    return _set_volunteer_status(application_id, 'contacted', "Marked {name}'s application as contacted.")


@admin_bp.route('/volunteer-applications/<int:application_id>/archive', methods=['POST'])
@permission_required('volunteer_applications')
def volunteer_application_archive(application_id):
    return _set_volunteer_status(application_id, 'archived', "Archived {name}'s application.")


@admin_bp.route('/volunteer-applications/<int:application_id>/reopen', methods=['POST'])
@permission_required('volunteer_applications')
def volunteer_application_reopen(application_id):
    return _set_volunteer_status(application_id, 'new', "Reopened {name}'s application.")


@admin_bp.route('/volunteer-applications/<int:application_id>/delete', methods=['POST'])
@permission_required('volunteer_applications')
def volunteer_application_delete(application_id):
    application = VolunteerApplication.query.get_or_404(application_id)  # single row, nothing references it
    name = application.full_name
    db.session.delete(application)
    db.session.commit()
    flash(f"Deleted {name}'s volunteer application.", 'success')
    return redirect(url_for('admin.volunteer_applications_list'))
