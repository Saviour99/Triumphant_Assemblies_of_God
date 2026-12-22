"""
Admin dashboard: Gallery (public /gallery photos and videos).

Section key 'gallery' is ALWAYS granted to every active admin account
(models.ALWAYS_GRANTED_SECTIONS), so admins, developers and pastors can all
add and delete gallery items; `@permission_required('gallery')` still runs
the usual signed-in / active-admin checks on every route.

Routes register onto `admin_bp` (imported at the bottom of app/admin.py).
Uploads are validated by magic bytes, stored under
static/uploads/gallery/{photos,videos}/ with a random name, then shrunk via
app/media.py (images inline, MP4 on the background worker). Deletes are
single-row and also remove the row's files.
"""

import os
import uuid

from flask import render_template, redirect, url_for, flash, request, current_app
from flask_login import current_user
from flask_wtf import FlaskForm
from werkzeug.utils import secure_filename
from wtforms import (
    StringField, TextAreaField, BooleanField, DateField, MultipleFileField, FileField, RadioField
)
from wtforms.validators import DataRequired, Length, Optional

from app import db
from app.admin import admin_bp, _paginate
from app.decorators import permission_required
from app.models import GalleryPhoto, GalleryVideo
from app.utils import sanitize_text, is_youtube_url, is_valid_photo_file
from app.media import process_uploaded_image, schedule_compression


PHOTO_MAX_BYTES = 8 * 1024 * 1024        # per photo
POSTER_MAX_BYTES = 2 * 1024 * 1024
# Uploaded videos must fit in one request: MAX_CONTENT_LENGTH (config.py)
# is 16 MB for the whole request, so the video gets 15 MB and longer
# videos go on YouTube. Not raised on purpose: the limit is app-wide.
VIDEO_MAX_BYTES = 15 * 1024 * 1024
MAX_PHOTOS_PER_BATCH = 20
ADMIN_GALLERY_PAGE_SIZE = 24
ALBUM_SUGGESTIONS = ['Sunday service', 'Youth', 'Events', 'Programmes', 'Choir', 'Outreach']

PHOTO_DIR = 'gallery/photos'   # under UPLOAD_FOLDER (= static/uploads)
VIDEO_DIR = 'gallery/videos'


# ============ FORMS ============

class GalleryPhotoUploadForm(FlaskForm):
    photos = MultipleFileField('Photos')
    caption = StringField('Caption', validators=[Optional(), Length(max=255)])
    album = StringField('Album', validators=[Optional(), Length(max=100)])
    taken_on = DateField('Date taken', validators=[Optional()])
    is_published = BooleanField('Show on the website', default=True)


class GalleryPhotoEditForm(FlaskForm):
    caption = StringField('Caption', validators=[Optional(), Length(max=255)])
    album = StringField('Album', validators=[Optional(), Length(max=100)])
    taken_on = DateField('Date taken', validators=[Optional()])
    is_published = BooleanField('Show on the website', default=True)


class GalleryVideoForm(FlaskForm):
    title = StringField('Title', validators=[DataRequired(), Length(max=255)])
    description = TextAreaField('Description', validators=[Optional(), Length(max=2000)])
    source = RadioField('Video source', choices=[('youtube', 'YouTube link'), ('upload', 'Upload a file')],
                        default='youtube')
    youtube_url = StringField('YouTube link', validators=[Optional(), Length(max=500)])
    video = FileField('Video file')
    poster = FileField('Cover image')
    remove_poster = BooleanField('Remove current cover image')
    taken_on = DateField('Date', validators=[Optional()])
    is_published = BooleanField('Show on the website', default=True)


# ============ FILE HELPERS ============

def _upload_root():
    return os.path.realpath(current_app.config['UPLOAD_FOLDER'])


def _file_size(file_storage):
    stream = file_storage.stream
    try:
        stream.seek(0, os.SEEK_END)
        return stream.tell()
    finally:
        stream.seek(0)


def _video_kind(file_storage):
    """'mp4' / 'webm' from the file's magic bytes, else None."""
    try:
        header = file_storage.stream.read(12)
    finally:
        file_storage.stream.seek(0)
    if len(header) >= 8 and header[4:8] == b'ftyp':
        return 'mp4'
    if header[:4] == b'\x1a\x45\xdf\xa3':  # EBML (Matroska/WebM)
        return 'webm'
    return None


def _store(file_storage, subdir, ext=None):
    """Save under UPLOAD_FOLDER/<subdir>/ with a random prefix. Returns
    (absolute path, static/-relative path)."""
    original = secure_filename(file_storage.filename or '') or 'file'
    stem, orig_ext = os.path.splitext(original)
    ext = ext or orig_ext.lower().lstrip('.') or 'bin'
    stored = f"{uuid.uuid4().hex}_{stem[:60] or 'file'}.{ext}"
    dest_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], subdir)
    os.makedirs(dest_dir, exist_ok=True)
    abs_path = os.path.join(dest_dir, stored)
    file_storage.save(abs_path)
    return abs_path, f"uploads/{subdir}/{stored}"


def _photo_ext(file_storage):
    try:
        header = file_storage.stream.read(12)
    finally:
        file_storage.stream.seek(0)
    if header.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if header.startswith(b'\x89PNG'):
        return 'png'
    return 'webp'


def _store_image(file_storage, subdir):
    """Save an already-validated image and let app/media.py shrink it.
    The stored name can change (large PNG photo -> .jpg)."""
    abs_path, rel = _store(file_storage, subdir, ext=_photo_ext(file_storage))
    final_abs = process_uploaded_image(abs_path)
    return rel.rsplit('/', 1)[0] + '/' + os.path.basename(final_abs)


def _remove_file(relative_path):
    """Delete a stored upload. Only paths inside UPLOAD_FOLDER/gallery/ are
    ever touched."""
    if not relative_path or not relative_path.startswith('uploads/gallery/'):
        return
    root = _upload_root()
    target = os.path.realpath(os.path.join(root, relative_path[len('uploads/'):]))
    if not target.startswith(os.path.join(root, 'gallery') + os.sep):
        return
    try:
        if os.path.exists(target):
            os.remove(target)
    except OSError:
        current_app.logger.warning('gallery: could not remove %s', target)


def _clean_album(value):
    return sanitize_text(value or '', single_line=True, max_length=100) or None


def _existing_albums():
    rows = (db.session.query(GalleryPhoto.album)
            .filter(GalleryPhoto.album.isnot(None), GalleryPhoto.album != '')
            .distinct().order_by(GalleryPhoto.album.asc()).all())
    names = [r[0] for r in rows]
    for s in ALBUM_SUGGESTIONS:
        if s not in names:
            names.append(s)
    return names


def _valid_youtube(url):
    embed = current_app.jinja_env.globals['youtube_embed_url']
    return bool(url) and is_youtube_url(url) and bool(embed(url))


def _poster_problem(file_storage):
    if not is_valid_photo_file(file_storage):
        return 'The cover image must be a JPG, PNG or WebP picture.'
    if _file_size(file_storage) > POSTER_MAX_BYTES:
        return 'The cover image must be 2 MB or smaller.'
    return None


def _has_file(file_storage):
    return bool(file_storage and getattr(file_storage, 'filename', ''))


# ============ PHOTOS ============

@admin_bp.route('/gallery')
@permission_required('gallery')
def gallery():
    return redirect(url_for('admin.gallery_photos'))


@admin_bp.route('/gallery/photos', methods=['GET', 'POST'])
@permission_required('gallery')
def gallery_photos():
    form = GalleryPhotoUploadForm()
    if request.method == 'POST':
        if not form.validate_on_submit():
            flash('Please check the details and try again.', 'danger')
        else:
            files = [f for f in request.files.getlist('photos') if _has_file(f)]
            if not files:
                flash('Choose at least one photo to upload.', 'danger')
            elif len(files) > MAX_PHOTOS_PER_BATCH:
                flash(f'Upload up to {MAX_PHOTOS_PER_BATCH} photos at a time.', 'danger')
            else:
                caption = sanitize_text(form.caption.data or '', single_line=True, max_length=255) or None
                album = _clean_album(form.album.data)
                added, rejected = 0, []
                for f in files:
                    name = secure_filename(f.filename or '') or 'file'
                    if not is_valid_photo_file(f):
                        rejected.append(f'{name} (not a JPG, PNG or WebP photo)')
                        continue
                    if _file_size(f) > PHOTO_MAX_BYTES:
                        rejected.append(f'{name} (bigger than 8 MB)')
                        continue
                    db.session.add(GalleryPhoto(
                        image_filename=_store_image(f, PHOTO_DIR),
                        caption=caption, album=album, taken_on=form.taken_on.data,
                        is_published=bool(form.is_published.data),
                        uploaded_by_admin_id=current_user.id,
                    ))
                    added += 1
                if added:
                    db.session.commit()
                    flash(f"{added} photo{'s' if added != 1 else ''} added to the gallery.", 'success')
                if rejected:
                    flash('Not uploaded: ' + '; '.join(rejected) + '.', 'danger')
                if added:
                    return redirect(url_for('admin.gallery_photos'))

    pagination = _paginate(GalleryPhoto.query.order_by(GalleryPhoto.created_at.desc(), GalleryPhoto.id.desc()),
                           per_page=ADMIN_GALLERY_PAGE_SIZE)
    return render_template('admin/gallery_photos.html', form=form, photos=pagination.items,
                           pagination=pagination, albums=_existing_albums(),
                           max_photos=MAX_PHOTOS_PER_BATCH,
                           request_limit=current_app.config.get('MAX_CONTENT_LENGTH') or 0)


@admin_bp.route('/gallery/photos/<int:photo_id>/edit', methods=['GET', 'POST'])
@permission_required('gallery')
def gallery_photo_edit(photo_id):
    photo = GalleryPhoto.query.get_or_404(photo_id)
    form = GalleryPhotoEditForm(obj=photo)
    if form.validate_on_submit():
        photo.caption = sanitize_text(form.caption.data or '', single_line=True, max_length=255) or None
        photo.album = _clean_album(form.album.data)
        photo.taken_on = form.taken_on.data
        photo.is_published = bool(form.is_published.data)
        db.session.commit()
        flash('Photo updated.', 'success')
        return redirect(url_for('admin.gallery_photos'))
    return render_template('admin/gallery_photo_form.html', form=form, photo=photo, albums=_existing_albums())


@admin_bp.route('/gallery/photos/<int:photo_id>/delete', methods=['POST'])
@permission_required('gallery')
def gallery_photo_delete(photo_id):
    photo = GalleryPhoto.query.get_or_404(photo_id)  # single row, nothing references it
    path = photo.image_filename
    db.session.delete(photo)
    db.session.commit()
    _remove_file(path)
    flash('Photo deleted.', 'success')
    return redirect(url_for('admin.gallery_photos', page=request.args.get('page', type=int) or None))


# ============ VIDEOS ============

@admin_bp.route('/gallery/videos')
@permission_required('gallery')
def gallery_videos():
    pagination = _paginate(GalleryVideo.query.order_by(GalleryVideo.created_at.desc(), GalleryVideo.id.desc()),
                           per_page=ADMIN_GALLERY_PAGE_SIZE)
    return render_template('admin/gallery_videos.html', videos=pagination.items, pagination=pagination)


def _render_video_form(form, video):
    return render_template('admin/gallery_video_form.html', form=form, video=video,
                           video_max_mb=VIDEO_MAX_BYTES // (1024 * 1024),
                           request_limit=current_app.config.get('MAX_CONTENT_LENGTH') or 0)


@admin_bp.route('/gallery/videos/add', methods=['GET', 'POST'])
@permission_required('gallery')
def gallery_video_add():
    form = GalleryVideoForm()
    if form.validate_on_submit():
        poster = request.files.get('poster')
        problem = _poster_problem(poster) if _has_file(poster) else None
        video_file = request.files.get('video')
        kind = None
        if form.source.data == 'youtube':
            if not _valid_youtube((form.youtube_url.data or '').strip()):
                form.youtube_url.errors.append('Enter a YouTube video link, e.g. https://www.youtube.com/watch?v=...')
                problem = problem or 'invalid'
        else:
            if not _has_file(video_file):
                form.video.errors.append('Choose a video file to upload.')
                problem = problem or 'invalid'
            else:
                kind = _video_kind(video_file)
                if not kind:
                    form.video.errors.append('Only MP4 or WebM videos can be uploaded.')
                    problem = problem or 'invalid'
                elif _file_size(video_file) > VIDEO_MAX_BYTES:
                    form.video.errors.append(f'The video must be {VIDEO_MAX_BYTES // (1024 * 1024)} MB or smaller. '
                                             'For longer videos, upload to YouTube and add the link.')
                    problem = problem or 'invalid'
        if problem:
            if problem != 'invalid':
                form.poster.errors.append(problem)
            return _render_video_form(form, None)

        video = GalleryVideo(
            title=sanitize_text(form.title.data, single_line=True, max_length=255),
            description=sanitize_text(form.description.data or '') or None,
            source=form.source.data,
            taken_on=form.taken_on.data,
            is_published=bool(form.is_published.data),
            uploaded_by_admin_id=current_user.id,
        )
        abs_video = None
        if form.source.data == 'youtube':
            video.youtube_url = form.youtube_url.data.strip()
        else:
            abs_video, video.video_filename = _store(video_file, VIDEO_DIR, ext=kind)
        if _has_file(poster):
            video.poster_filename = _store_image(poster, VIDEO_DIR)
        db.session.add(video)
        db.session.commit()
        if abs_video:
            schedule_compression(abs_video)  # MP4 only; WebM is kept as uploaded
        flash('Video added to the gallery.', 'success')
        return redirect(url_for('admin.gallery_videos'))
    return _render_video_form(form, None)


@admin_bp.route('/gallery/videos/<int:video_id>/edit', methods=['GET', 'POST'])
@permission_required('gallery')
def gallery_video_edit(video_id):
    video = GalleryVideo.query.get_or_404(video_id)
    form = GalleryVideoForm(obj=video)
    if request.method == 'GET':
        form.source.data = video.source
    if form.validate_on_submit():
        poster = request.files.get('poster')
        if _has_file(poster):
            problem = _poster_problem(poster)
            if problem:
                form.poster.errors.append(problem)
                return _render_video_form(form, video)
        if video.source == 'youtube':
            url = (form.youtube_url.data or '').strip()
            if not _valid_youtube(url):
                form.youtube_url.errors.append('Enter a YouTube video link, e.g. https://www.youtube.com/watch?v=...')
                return _render_video_form(form, video)
            video.youtube_url = url
        video.title = sanitize_text(form.title.data, single_line=True, max_length=255)
        video.description = sanitize_text(form.description.data or '') or None
        video.taken_on = form.taken_on.data
        video.is_published = bool(form.is_published.data)
        old_poster = None
        if _has_file(poster):
            old_poster = video.poster_filename
            video.poster_filename = _store_image(poster, VIDEO_DIR)
        elif form.remove_poster.data and video.poster_filename:
            old_poster = video.poster_filename
            video.poster_filename = None
        db.session.commit()
        _remove_file(old_poster)
        flash('Video updated.', 'success')
        return redirect(url_for('admin.gallery_videos'))
    return _render_video_form(form, video)


@admin_bp.route('/gallery/videos/<int:video_id>/delete', methods=['POST'])
@permission_required('gallery')
def gallery_video_delete(video_id):
    video = GalleryVideo.query.get_or_404(video_id)  # single row, nothing references it
    files = [video.video_filename, video.poster_filename]
    db.session.delete(video)
    db.session.commit()
    for path in files:
        _remove_file(path)
    flash('Video deleted.', 'success')
    return redirect(url_for('admin.gallery_videos'))
