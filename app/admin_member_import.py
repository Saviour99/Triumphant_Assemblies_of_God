"""
Members > Import members: upload a CSV / .xlsx, preview every row, confirm,
then see a summary with a CSV of the rows that were skipped. Parsing,
validation and the insert itself live in app/member_import.py. Registers on
admin_bp (imported at the bottom of app/admin.py). Section: 'members'.

The parsed preview is kept server-side in instance/member_imports/<token>
(never in the cookie session), bound to the admin who uploaded it, and
expires after 30 minutes.
"""

from datetime import datetime, timezone

from flask import Response, abort, current_app, flash, redirect, render_template, url_for
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileRequired

from app import db, limiter
from app.admin import admin_bp
from app.decorators import permission_required
from app import member_import as mi


class MemberImportForm(FlaskForm):
    file = FileField('Member list', validators=[FileRequired('Choose a CSV or Excel file to upload.')])


class MemberImportConfirmForm(FlaskForm):
    """CSRF token only."""


def _instance():
    return current_app.instance_path


def _owned(data):
    """A preview/result belongs to the admin who uploaded it."""
    if not data or data.get('admin_id') != current_user.id:
        return None
    return data


def _csv_response(body, filename):
    resp = Response(body, mimetype='text/csv')
    resp.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


@admin_bp.route('/members/import', methods=['GET', 'POST'])
@permission_required('members')
@limiter.limit('20 per hour', methods=['POST'])
def member_import():
    form = MemberImportForm()
    if form.validate_on_submit():
        upload = form.file.data
        filename = (upload.filename or '').strip() or 'upload'
        data = upload.stream.read(mi.MAX_FILE_BYTES + 1)
        try:
            preview = mi.parse_upload(filename, data)
        except mi.ImportFileError as exc:
            flash(str(exc), 'danger')
            return render_template('admin/member_import.html', form=form, **_limits()), 400
        candidates = [r['values']['email'] for r in preview['rows'] if r['status'] == 'add']
        mi.mark_duplicates(preview['rows'], mi.existing_member_emails(candidates))
        preview['admin_id'] = current_user.id
        mi.purge_expired(_instance())
        token = mi.save_preview(_instance(), preview)
        return redirect(url_for('admin.member_import_preview', token=token))
    return render_template('admin/member_import.html', form=form, **_limits())


def _limits():
    return {'max_rows': mi.MAX_ROWS, 'max_mb': mi.MAX_FILE_BYTES // (1024 * 1024),
            'template_headers': mi.template_headers()}


@admin_bp.route('/members/import/template.csv')
@permission_required('members')
def member_import_template():
    return _csv_response(mi.template_csv(), 'member-import-template.csv')


@admin_bp.route('/members/export.csv')
@permission_required('members')
def member_export_csv():
    """Every member, every field the import can accept plus a few the
    admin list doesn't show — the import feature's missing counterpart."""
    from app.models import Member
    members = Member.query.order_by(Member.full_name.asc()).all()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d')
    return _csv_response(mi.members_export_csv(members), f'members-{stamp}.csv')


@admin_bp.route('/members/import/<token>')
@permission_required('members')
def member_import_preview(token):
    preview = _owned(mi.load_preview(_instance(), token))
    if not preview:
        if _owned(mi.load_result(_instance(), token)):
            return redirect(url_for('admin.member_import_result', token=token))
        flash('That import preview has expired or was already used. Upload the file again.', 'warning')
        return redirect(url_for('admin.member_import'))
    return render_template('admin/member_import_preview.html', preview=preview, token=token,
                           counts=mi.summarize(preview['rows']), form=MemberImportConfirmForm(),
                           field_labels={a: l for a, l, _, _ in mi.FIELD_SPECS})


@admin_bp.route('/members/import/<token>/confirm', methods=['POST'])
@permission_required('members')
@limiter.limit('20 per hour')
def member_import_confirm(token):
    form = MemberImportConfirmForm()
    if not form.validate_on_submit():
        abort(400)
    preview = _owned(mi.load_preview(_instance(), token))
    if not preview:
        if _owned(mi.load_result(_instance(), token)):
            return redirect(url_for('admin.member_import_result', token=token))
        flash('That import preview has expired or was already used. Upload the file again.', 'warning')
        return redirect(url_for('admin.member_import'))
    preview = _owned(mi.claim_preview(_instance(), token))
    if not preview:
        flash('This import is already running or finished.', 'warning')
        return redirect(url_for('admin.members_list'))

    try:
        added, rows = mi.run_import(preview, db.session)
    except Exception:
        db.session.rollback()
        mi.release_claim(_instance(), token)
        current_app.logger.exception('Member import failed (admin %s, file %r)',
                                     current_user.id, preview.get('filename'))
        flash('The import failed and nothing was added. Please try again.', 'danger')
        return redirect(url_for('admin.member_import_preview', token=token))

    counts = mi.summarize(rows)
    counts['add'] = added
    current_app.logger.info(
        'Member import by admin %s (%s): file=%r rows=%d added=%d duplicates=%d invalid=%d',
        current_user.id, current_user.username, preview.get('filename'), counts['total'],
        added, counts['duplicate'], counts['invalid'])
    mi.save_result(_instance(), token, {
        'admin_id': current_user.id, 'filename': preview.get('filename'),
        'fields': preview.get('fields', []), 'counts': counts,
        'imported_at': datetime.now(timezone.utc).strftime('%d %b %Y, %H:%M UTC'),
        'rows': [r for r in rows if r['status'] != 'add'],
        'added': [{'line': r['line'], 'name': r['values']['full_name'], 'email': r['values']['email'],
                   'member_code': r.get('member_code')} for r in rows if r['status'] == 'add'][:500],
    })
    flash(f'{added} member{"s" if added != 1 else ""} imported.', 'success')
    return redirect(url_for('admin.member_import_result', token=token))


@admin_bp.route('/members/import/<token>/result')
@permission_required('members')
def member_import_result(token):
    result = _owned(mi.load_result(_instance(), token))
    if not result:
        flash('That import summary has expired.', 'warning')
        return redirect(url_for('admin.members_list'))
    return render_template('admin/member_import_result.html', result=result, token=token,
                           field_labels={a: l for a, l, _, _ in mi.FIELD_SPECS})


@admin_bp.route('/members/import/<token>/skipped.csv')
@permission_required('members')
def member_import_skipped_csv(token):
    data = _owned(mi.load_result(_instance(), token)) or _owned(mi.load_preview(_instance(), token))
    if not data:
        abort(404)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d')
    return _csv_response(mi.skipped_rows_csv(data['rows'], data.get('fields', [])),
                         f'member-import-skipped-{stamp}.csv')
