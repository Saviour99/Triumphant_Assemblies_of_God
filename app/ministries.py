"""
Church ministries (public /ministries listing + /ministries/<slug> "know
more" detail pages): slug helper, cached public queries, image file
helpers.

Admin CRUD lives in app/admin_ministries.py (routes on admin_bp, section
key 'ministries'); the public ministries pages read get_published_ministries()
/ get_published_ministry_by_slug(). Images are stored under
static/uploads/ministries/ (same uuid-prefixed-filename + app/media.py
optimise_new_image() pattern as event/testimony images).
"""

import os
import re
import uuid

from flask import current_app
from markupsafe import Markup, escape
from werkzeug.utils import secure_filename

from app import cache

IMAGE_EXTENSIONS = ['jpg', 'jpeg', 'png', 'gif']
IMAGE_MAX_BYTES = 2 * 1024 * 1024
IMAGE_SUBDIR = 'ministries'
LIST_CACHE_KEY = 'public_ministries_list'
CACHE_TIMEOUT = 300

_SLUG_APOSTROPHE = re.compile(r"['‘’]")
_SLUG_INVALID = re.compile(r'[^a-z0-9]+')


def slugify(text):
    """Lowercase, hyphen-separated, URL-safe slug from free text
    ("Children's Ministry" -> 'childrens-ministry'). Apostrophes are
    dropped rather than turned into a hyphen, so a possessive name doesn't
    end up with an awkward "-s-" in the slug. Never raises; an input with
    no letters/digits yields ''."""
    text = (text or '').strip().lower()
    text = _SLUG_APOSTROPHE.sub('', text)
    text = _SLUG_INVALID.sub('-', text)
    return text.strip('-')


def unique_slug(name, requested_slug=None, exclude_id=None):
    """A unique, URL-safe slug for a Ministry: `requested_slug` if given
    (still slugified), else derived from `name`; 'ministry' if both are
    empty. Appends -2, -3, ... until it doesn't collide with another row
    (exclude_id lets an edit keep its own slug)."""
    from app.models import Ministry
    base = slugify(requested_slug) or slugify(name) or 'ministry'
    slug = base
    n = 2
    while True:
        query = Ministry.query.filter_by(slug=slug)
        if exclude_id is not None:
            query = query.filter(Ministry.id != exclude_id)
        if query.first() is None:
            return slug
        slug = f'{base}-{n}'
        n += 1


_DETAIL_BOLD_RE = re.compile(r'\*\*(.+?)\*\*')


def _format_detail_inline(text):
    """Plain text -> safe Markup with **bold** support. Everything else is
    HTML-escaped first, so text typed into detail_content can't inject
    markup; the only tag ever added is a literal <strong>."""
    out = []
    pos = 0
    for m in _DETAIL_BOLD_RE.finditer(text):
        out.append(escape(text[pos:m.start()]))
        out.append(Markup('<strong>{0}</strong>').format(m.group(1)))
        pos = m.end()
    out.append(escape(text[pos:]))
    return Markup('').join(out)


def render_detail_content(text):
    """Ministry detail_content -> safe HTML for the public "know more" page.

    Same lightweight writing convention already used for the newsletter
    composer (app/newsletter_render.py::format_body), so admins only learn
    one convention: a blank line starts a new paragraph, a line starting
    with "- " becomes a bullet, and **double asterisks** make text bold
    (handy as a sub-heading line, e.g. "**TAG SHS Hub**"). Unlike the email
    renderer this emits plain <p>/<ul>/<li>/<strong> tags with no inline
    styles, so the public site's own CSS applies. Registered as the Jinja
    global `render_detail_content` (app/__init__.py). Never raises: a
    falsy/odd value just renders no blocks."""
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n')
    blocks = re.split(r'\n[ \t]*\n', text)
    html = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split('\n') if ln.strip()]
        if not lines:
            continue
        para, bullets = [], []

        def flush_para():
            if para:
                html.append(Markup('<p>{0}</p>').format(
                    Markup('<br>').join(_format_detail_inline(p) for p in para)))
                para.clear()

        def flush_bullets():
            if bullets:
                items = Markup('').join(
                    Markup('<li>{0}</li>').format(_format_detail_inline(b)) for b in bullets)
                html.append(Markup('<ul>{0}</ul>').format(items))
                bullets.clear()

        for ln in lines:
            if ln.startswith('- '):
                flush_para()
                bullets.append(ln[2:].strip())
            else:
                flush_bullets()
                para.append(ln)
        flush_para()
        flush_bullets()
    return Markup('\n').join(html)


def get_published_ministries():
    """Published ministries for the public /ministries page, ordered by
    display_order then id. Cached as plain dicts (never ORM objects) so the
    cached value can't go stale against a closed session. Invalidated by
    clear_ministries_cache() on every admin change. Never raises: a DB
    error shows the page with no ministries rather than a 500."""
    cached = cache.get(LIST_CACHE_KEY)
    if cached is not None:
        return cached
    from app.models import Ministry
    try:
        rows = (Ministry.query
                .filter_by(is_published=True)
                .order_by(Ministry.display_order.asc(), Ministry.id.asc())
                .all())
    except Exception:
        current_app.logger.exception('ministries: list query failed')
        return []
    data = [{
        'name': r.name,
        'slug': r.slug,
        'short_description': r.short_description,
        'image_filename': r.image_filename,
        'icon': r.icon,
    } for r in rows]
    cache.set(LIST_CACHE_KEY, data, timeout=CACHE_TIMEOUT)
    return data


def get_published_ministry_by_slug(slug):
    """One published ministry (with detail_content) for the "know more"
    page, or None if the slug doesn't exist / isn't published. Not cached
    (one row, low traffic) — always reads the live record."""
    from app.models import Ministry
    if not slug:
        return None
    try:
        return Ministry.query.filter_by(slug=slug, is_published=True).first()
    except Exception:
        current_app.logger.exception('ministries: detail query failed')
        return None


def clear_ministries_cache():
    cache.delete(LIST_CACHE_KEY)


def save_ministry_image(file_storage):
    """Save an already-validated (magic bytes + size) upload under
    static/uploads/ministries/<uuid>_<name>.<ext>, compress it via
    app/media.py, and return the static/-relative path to store (same
    pattern as app/admin_manage.py::_save_event_image)."""
    from app.media import optimise_new_image
    filename = secure_filename(file_storage.filename or 'ministry.jpg')
    stored_name = f'{uuid.uuid4().hex}_{filename}'
    dest_dir = os.path.join(current_app.config['UPLOAD_FOLDER'], IMAGE_SUBDIR)
    os.makedirs(dest_dir, exist_ok=True)
    abs_path = os.path.join(dest_dir, stored_name)
    file_storage.save(abs_path)
    return optimise_new_image(abs_path, f'uploads/{IMAGE_SUBDIR}/{stored_name}')


def remove_ministry_image(relative_path):
    """Delete one stored ministry image. Refuses anything outside
    static/uploads/ministries/ (defence against a tampered path)."""
    if not relative_path or not relative_path.startswith(f'uploads/{IMAGE_SUBDIR}/'):
        return
    images_dir = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'], IMAGE_SUBDIR))
    target = os.path.realpath(os.path.join(current_app.config['UPLOAD_FOLDER'],
                                           relative_path[len('uploads/'):]))
    if os.path.dirname(target) != images_dir:
        return
    try:
        os.remove(target)
    except OSError:
        pass
