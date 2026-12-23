"""
E-book categories (owner request: "let the admin add more categories").

Admin CRUD lives in app/admin_ebook_categories.py (routes on admin_bp,
'ebooks' section key — the same permission that already gates e-book
management, so this doesn't need a new sidebar entry/permission). The
public reading-list pages (app/routes.py::blog_worship / blog_leadership /
blog_ebook_category) read get_active_categories() for the category chips
and app/utils.py::get_ebooks_by_category(slug) for each category's books.

migrate_legacy_categories() is the one-off (idempotent) ORM migration
described in CLAUDE.md's ebooks section: it seeds 'Worship' and
'Leadership' (from the old fixed Ebook.category strings) plus 'Books' (the
owner asked for it by name), then backfills Ebook.category_id on every
existing row so nothing stops resolving to a real category. Safe to import
and re-run any number of times — see scripts/migrate_ebook_categories.py.
"""

import re

from flask import current_app

from app import cache

LIST_CACHE_KEY = 'public_ebook_categories_list'
CACHE_TIMEOUT = 300

_SLUG_APOSTROPHE = re.compile(r"['‘’]")
_SLUG_INVALID = re.compile(r'[^a-z0-9]+')

# (slug, name) seeded once by migrate_legacy_categories(), in display order.
# 'worship'/'leadership' preserve the meaning of the old fixed Ebook.category
# strings; 'books' is the new category the owner explicitly asked for.
LEGACY_SEED_CATEGORIES = [
    ('worship', 'Worship'),
    ('leadership', 'Leadership'),
    ('books', 'Books'),
]


def slugify(text):
    """Lowercase, hyphen-separated, URL-safe slug (same convention as
    app/ministries.py::slugify). Never raises; no letters/digits -> ''."""
    text = (text or '').strip().lower()
    text = _SLUG_APOSTROPHE.sub('', text)
    text = _SLUG_INVALID.sub('-', text)
    return text.strip('-')


def unique_category_slug(name, requested_slug=None, exclude_id=None):
    """A unique, URL-safe slug for an EbookCategory — `requested_slug` if
    given, else derived from `name`; 'category' if both are empty. Appends
    -2, -3, ... on collision (exclude_id lets an edit keep its own slug)."""
    from app.models import EbookCategory
    base = slugify(requested_slug) or slugify(name) or 'category'
    slug = base
    n = 2
    while True:
        query = EbookCategory.query.filter_by(slug=slug)
        if exclude_id is not None:
            query = query.filter(EbookCategory.id != exclude_id)
        if query.first() is None:
            return slug
        slug = f'{base}-{n}'
        n += 1


def get_active_categories():
    """Active categories, in admin display order, for the public category
    chips/tabs — cached as plain dicts (never ORM objects). Invalidated by
    clear_ebook_categories_cache() on every admin change. Never raises: a
    DB error renders the page with no chips rather than a 500."""
    cached = cache.get(LIST_CACHE_KEY)
    if cached is not None:
        return cached
    from app.models import EbookCategory
    try:
        rows = (EbookCategory.query
                .filter_by(is_active=True)
                .order_by(EbookCategory.display_order.asc(), EbookCategory.id.asc())
                .all())
    except Exception:
        current_app.logger.exception('ebook_categories: list query failed')
        return []
    data = [{
        'id': r.id,
        'name': r.name,
        'slug': r.slug,
        'description': r.description,
    } for r in rows]
    cache.set(LIST_CACHE_KEY, data, timeout=CACHE_TIMEOUT)
    return data


def clear_ebook_categories_cache():
    cache.delete(LIST_CACHE_KEY)


def migrate_legacy_categories():
    """One-off, idempotent ORM migration (CLAUDE.md: additive/updates only,
    never a destructive rewrite):

    1. Create the 'worship' / 'leadership' / 'books' EbookCategory rows if
       they don't already exist (matched by slug, so re-running is a no-op).
    2. For every Ebook whose category_id is still NULL, look up its old
       `category` string ('worship' | 'leadership') and link it to the
       matching EbookCategory. A row with no recognizable old value, or no
       old value at all, is left as NULL rather than guessed at.

    Returns a dict summary (categories_created, ebooks_linked) for the
    calling script to print. Never deletes or overwrites a value that was
    already set by an admin.
    """
    from app import db
    from app.models import Ebook, EbookCategory

    categories_created = 0
    by_slug = {c.slug: c for c in EbookCategory.query.all()}
    for slug, name in LEGACY_SEED_CATEGORIES:
        if slug in by_slug:
            continue
        category = EbookCategory(
            name=name, slug=slug,
            display_order=len(by_slug) + 1,
            is_active=True,
        )
        db.session.add(category)
        db.session.flush()  # get category.id without a separate commit
        by_slug[slug] = category
        categories_created += 1

    ebooks_linked = 0
    for ebook in Ebook.query.filter(Ebook.category_id.is_(None)).all():
        old_slug = (ebook.category or '').strip().lower()
        category = by_slug.get(old_slug)
        if category is not None:
            ebook.category_id = category.id
            ebooks_linked += 1

    db.session.commit()
    clear_ebook_categories_cache()
    return {'categories_created': categories_created, 'ebooks_linked': ebooks_linked}
