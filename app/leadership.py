"""
"Our leadership team" board (About page): cached public query + photo file
helpers.

Admin CRUD lives in app/admin_leadership.py (routes on admin_bp, restricted
to developer + pastor); the public About page reads
`get_published_leadership_members()`. Photos are stored under
static/uploads/leadership/ with random names.
"""

import os
import uuid

from flask import current_app
from werkzeug.utils import secure_filename

from app import cache

PHOTO_EXTENSIONS = ['jpg', 'jpeg', 'png', 'webp']
PHOTO_MAX_BYTES = 3 * 1024 * 1024
PHOTO_SUBDIR = 'leadership'
CACHE_KEY = 'public_leadership_members'
CACHE_TIMEOUT = 300


def get_published_leadership_members():
    """Published leadership-team members for the About page, ordered by
    display_order then id. Cached as plain dicts (never ORM objects) so the
    cached value can't go stale against a closed session. Invalidated by
    clear_leadership_cache() on every admin change. Never raises: a DB
    error shows the page without the section."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    from app.models import LeadershipMember
    try:
        rows = (LeadershipMember.query
                .filter_by(is_published=True)
                .order_by(LeadershipMember.display_order.asc(), LeadershipMember.id.asc())
                .all())
    except Exception:
        current_app.logger.exception('leadership: query failed')
        return []
    data = [{
        'full_name': r.full_name,
        'role_pill': r.role_pill,
        'title': r.title,
        'tag_list': r.tag_list,
        'bio': r.bio,
        'scripture_text': r.scripture_text,
        'scripture_citation': r.scripture_citation,
        'contact_email': r.contact_email,
        'photo_filename': r.photo_filename,
        'initials': r.initials,
    } for r in rows]
    cache.set(CACHE_KEY, data, timeout=CACHE_TIMEOUT)
    return data


def clear_leadership_cache():
    cache.delete(CACHE_KEY)


def save_leadership_photo(file_storage):
    """Save an already-validated (magic bytes + size) upload under
    static/uploads/leadership/<uuid>.<ext>, compress it via app/media.py,
    and return the static/-relative path to store."""
    from app.media import process_uploaded_image
    original = secure_filename(file_storage.filename or '')
    ext = original.rsplit('.', 1)[-1].lower() if '.' in original else 'jpg'
    if ext not in PHOTO_EXTENSIONS:
        ext = 'jpg'
    stored_name = f"{uuid.uuid4().hex}.{ext}"
    dest_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], PHOTO_SUBDIR)
    os.makedirs(dest_dir, exist_ok=True)
    abs_path = os.path.join(dest_dir, stored_name)
    file_storage.save(abs_path)
    final_path = process_uploaded_image(abs_path, kind='photo')
    return f"uploads/{PHOTO_SUBDIR}/{os.path.basename(final_path)}"


def remove_leadership_photo(relative_path):
    """Delete one stored leadership photo. Refuses anything outside
    static/uploads/leadership/ (defence against a tampered path)."""
    if not relative_path or not relative_path.startswith(f'uploads/{PHOTO_SUBDIR}/'):
        return
    photos_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], PHOTO_SUBDIR))
    target = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'],
                                           relative_path[len('uploads/'):]))
    if os.path.dirname(target) != photos_dir:
        return
    try:
        os.remove(target)
    except OSError:
        pass
