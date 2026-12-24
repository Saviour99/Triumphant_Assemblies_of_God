"""
Admin: Hero / banner background images.

Owner request: the homepage hero and every inner-page banner background
("hero/banner background images" per `app/templates/public/_page_header.html`
and the homepage's `#hero` poster image) should be changeable by the
developer alone, not pastor, not a plain admin account, even one with
every grantable section ticked. That's why this is its own page, gated by
`@developer_required` (stricter than `@roles_required('developer', 'pastor')`,
which is what the general /admin/site-settings text-field page uses), and
why it isn't just another field on that page.

Storage is still the plain `site_settings` key/value table, no new model,
no schema change. The keys/defaults/labels live in
`app/site_settings.py::HERO_IMAGE_DEFAULTS` (kept separate from the main
`DEFAULTS`/`SETTING_KEYS` used by the general settings form, since those
drive a generic typed-text form that doesn't have these fields). Reading
and writing go through `app.site_settings.load_raw_settings()` /
`save_hero_image()`.

Upload handling mirrors app/admin_gallery.py: magic-byte check
(`is_valid_photo_file`: JPEG/PNG/WebP), then `app.media.process_uploaded_image`
(same 1920px-long-edge sizing as a gallery photo, since these are full-width
banner backgrounds, not avatar-sized), saved under
`UPLOAD_FOLDER/hero/<uuid>_<name>`. The previous file is removed only if it
was itself a previous upload under `uploads/hero/`; a bundled default
asset under `img/pages/...` / `img/...` is never deleted, since reverting to
"no custom upload" should stay possible by clearing settings by hand.
"""

import os
import uuid

from flask import render_template, redirect, url_for, flash, current_app
from flask_login import current_user
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed, FileSize
from wtforms.validators import Optional

from app.admin import admin_bp
from app.decorators import developer_required
from app.utils import is_valid_photo_file
from app.media import process_uploaded_image
from app import site_settings as ss

HERO_DIR = 'hero'  # under UPLOAD_FOLDER (= static/uploads)
HERO_MAX_BYTES = 8 * 1024 * 1024  # matches the gallery's per-photo limit
_ALLOWED_EXT = ['jpg', 'jpeg', 'png', 'webp']
_ALLOWED_MSG = 'Images only (jpg, jpeg, png, webp).'
_SIZE_MSG = 'Image must be 8MB or smaller.'


def _file_field(label):
    return FileField(label, validators=[
        Optional(),
        FileAllowed(_ALLOWED_EXT, _ALLOWED_MSG),
        FileSize(max_size=HERO_MAX_BYTES, message=_SIZE_MSG),
    ])


class HeroImagesForm(FlaskForm):
    """One optional FileField per HERO_IMAGE_DEFAULTS key: leave any of
    them blank to keep that page's current image; only the ones with a
    file chosen are replaced."""
    hero_image_home = _file_field(ss.HERO_IMAGE_LABELS['hero_image_home'])
    hero_image_members = _file_field(ss.HERO_IMAGE_LABELS['hero_image_members'])
    hero_image_blog = _file_field(ss.HERO_IMAGE_LABELS['hero_image_blog'])
    hero_image_ministries = _file_field(ss.HERO_IMAGE_LABELS['hero_image_ministries'])
    hero_image_sermons = _file_field(ss.HERO_IMAGE_LABELS['hero_image_sermons'])
    hero_image_about = _file_field(ss.HERO_IMAGE_LABELS['hero_image_about'])
    hero_image_contact = _file_field(ss.HERO_IMAGE_LABELS['hero_image_contact'])
    hero_image_giving = _file_field(ss.HERO_IMAGE_LABELS['hero_image_giving'])
    hero_image_testimonies = _file_field(ss.HERO_IMAGE_LABELS['hero_image_testimonies'])
    hero_image_devotionals = _file_field(ss.HERO_IMAGE_LABELS['hero_image_devotionals'])
    hero_image_legal = _file_field(ss.HERO_IMAGE_LABELS['hero_image_legal'])
    hero_image_payment = _file_field(ss.HERO_IMAGE_LABELS['hero_image_payment'])
    hero_image_search = _file_field(ss.HERO_IMAGE_LABELS['hero_image_search'])
    hero_image_events = _file_field(ss.HERO_IMAGE_LABELS['hero_image_events'])
    hero_image_gallery = _file_field(ss.HERO_IMAGE_LABELS['hero_image_gallery'])


def _save_hero_upload(file_storage):
    """Validate + store a new hero image. Returns the static/-relative path,
    or None if the file doesn't look like a real image."""
    if not is_valid_photo_file(file_storage):
        return None
    filename = os.path.basename(file_storage.filename or 'hero')
    stored_name = f'{uuid.uuid4().hex}_{filename}'
    dest_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], HERO_DIR)
    os.makedirs(dest_dir, exist_ok=True)
    abs_path = os.path.join(dest_dir, stored_name)
    file_storage.save(abs_path)
    final_abs = process_uploaded_image(abs_path)
    return f'uploads/{HERO_DIR}/{os.path.basename(final_abs)}'


def _remove_if_own_upload(relative_path):
    """Delete a previously-uploaded hero image file. Never touches a
    bundled default asset (anything not under uploads/hero/)."""
    if not relative_path or not relative_path.startswith(f'uploads/{HERO_DIR}/'):
        return
    abs_path = os.path.join(current_app.root_path, 'static', relative_path)
    try:
        if os.path.exists(abs_path):
            os.remove(abs_path)
    except OSError:
        current_app.logger.warning(f'Could not remove file: {abs_path}')


@admin_bp.route('/hero-images', methods=['GET', 'POST'])
@developer_required
def hero_images():
    current = ss.load_raw_settings()
    form = HeroImagesForm()

    if form.validate_on_submit():
        rejected = []
        saved = 0
        for key in ss.HERO_IMAGE_KEYS:
            file_storage = getattr(form, key).data
            if not file_storage:
                continue
            new_path = _save_hero_upload(file_storage)
            if new_path is None:
                rejected.append(ss.HERO_IMAGE_LABELS.get(key, key))
                continue
            previous = current.get(key)
            if ss.save_hero_image(key, new_path, current_user):
                _remove_if_own_upload(previous)
                saved += 1
            else:
                # Shouldn't happen (a fresh upload always differs), but
                # avoid leaving an orphaned file if it somehow does.
                _remove_if_own_upload(new_path)

        if rejected:
            flash('These files did not look like valid images and were not saved: '
                  + ', '.join(rejected), 'danger')
        if saved:
            flash(f'{saved} hero image{"s" if saved != 1 else ""} updated. '
                  'The public site shows the new image now.', 'success')
        elif not rejected:
            flash('Choose a file for at least one hero image to replace it.', 'info')
        return redirect(url_for('admin.hero_images'))

    rows = [{
        'key': key,
        'label': ss.HERO_IMAGE_LABELS[key],
        'current_path': current.get(key) or ss.HERO_IMAGE_DEFAULTS[key],
        'field': getattr(form, key),
    } for key in ss.HERO_IMAGE_KEYS]

    return render_template('admin/hero_images.html', form=form, rows=rows)
