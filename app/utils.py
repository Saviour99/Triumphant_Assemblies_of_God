"""
Shared input-sanitization and content-validation helpers, used by both the
public API endpoints (app/routes.py) and the admin dashboard (app/admin.py).
"""

import os
import re
from urllib.parse import urlparse

from flask import current_app
import email_validator as _email_validator_module
from email_validator import validate_email as _validate_email_lib, EmailNotValidError, caching_resolver

# WTForms' Email(check_deliverability=True) uses email-validator's global
# DNS timeout (15s by default), too long to block a request worker on.
_email_validator_module.DEFAULT_TIMEOUT = 3

_TITLE_CASE_MINOR_WORDS = {
    'a', 'an', 'and', 'as', 'at', 'but', 'by', 'for', 'if', 'in',
    'nor', 'of', 'on', 'or', 'so', 'the', 'to', 'up', 'yet', 'with',
}


def smart_title_case(text):
    """Normalize a sermon title typed in any mix of ALL CAPS / Title Case /
    lowercase into one consistent style: every word capitalized except a
    short list of minor connector words (unless it's the first or last
    word). Genuinely mixed-case words like "McDonald" or "iPhone" are left
    alone; fully-upper words like "FORCE" are brought down and
    recapitalized, since those are almost always just caps-lock, not an
    intentional acronym."""
    if not text:
        return text
    words = text.split(' ')
    result = []
    force_next = True  # start of the title always forces a capital
    for i, word in enumerate(words):
        if not word:
            result.append(word)
            continue
        has_internal_upper = any(c.isupper() for c in word[1:])
        has_lower = any(c.islower() for c in word)
        is_edge = force_next or i == len(words) - 1
        # A colon (or dash used as a separator) ends a clause; the next
        # word is capitalized even if it would otherwise be a minor word.
        force_next = word.endswith(':') or word.endswith('-')
        if has_internal_upper and has_lower and not word.isupper():
            result.append(word)
            continue
        lowered = word.lower()
        if not is_edge and lowered in _TITLE_CASE_MINOR_WORDS:
            result.append(lowered)
            continue
        # Capitalize the first LETTER, not just the first character:
        # leading punctuation (e.g. a stray "-" glued to the next word)
        # must not swallow the capital that belongs on the word itself.
        for j, ch in enumerate(word):
            if ch.isalpha():
                result.append(word[:j] + ch.upper() + word[j + 1:].lower())
                break
        else:
            result.append(word)
    return ' '.join(result)


def smart_name_case(text):
    """Capitalize each word of a person's name (first/middle/last, however
    many), e.g. "john kwame mensah" -> "John Kwame Mensah". Hyphenated and
    apostrophe'd names keep each segment capitalized too (e.g. "mary-anne"
    -> "Mary-Anne", "o'brien" -> "O'Brien")."""
    if not text:
        return text

    def cap_segment(seg):
        return seg[:1].upper() + seg[1:].lower() if seg else seg

    def cap_word(word):
        return '-'.join(
            "'".join(cap_segment(p) for p in part.split("'"))
            for part in word.split('-')
        )

    return ' '.join(cap_word(w) if w else w for w in text.split(' '))

from app import cache

# An HTML tag, comment or doctype: '<' immediately followed by a letter,
# '/', '!' or '?'. Requiring that keeps ordinary text such as "I <3 Jesus"
# or "a < b" intact; only things a browser would parse as markup are removed.
HTML_TAG_PATTERN = re.compile(r'<!--.*?-->|</?[A-Za-z!?][^>]*>', re.S)
# ASCII/C1 control characters except \t (0x09) and \n (0x0a). \r is
# normalised to \n before this runs.
CONTROL_CHARS_PATTERN = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f]')

YOUTUBE_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'}
FACEBOOK_HOSTS = {'facebook.com', 'www.facebook.com', 'm.facebook.com', 'fb.watch'}


def round_down_nearest(n, step):
    """Round a non-negative count DOWN to the nearest multiple of `step`
    (plain floor division), e.g. round_down_nearest(32, 10) -> 30,
    round_down_nearest(9, 10) -> 0. Used for the homepage "Years of
    service" stat (step=10)."""
    if n <= 0 or step <= 0:
        return 0
    return (n // step) * step


def round_member_stat(n):
    """Homepage "Members" stat, rounded DOWN for display (owner's rule):
    under 1000 rounds to the nearest 100; 1000 or more rounds to the
    nearest 1000. E.g. 803 -> 800, 244 -> 200, 999 -> 900, 1000 -> 1000,
    1999 -> 1000, 2000 -> 2000.

    Below 100 the owner asked to just show the real figure as it stands
    ("we've not gotten so many registrations, just display what you have")
    rather than round a small real count down to a misleading "0"."""
    if n <= 0:
        return 0
    if n < 100:
        return n
    if n < 1000:
        return round_down_nearest(n, 100)
    return round_down_nearest(n, 1000)

# Reused across calls so repeated submissions for the same domain (e.g. many
# @gmail.com signups) hit an in-memory DNS cache instead of a fresh lookup
# each time. This is process-local, separate from Flask-Caching.
_dns_resolver = caching_resolver(timeout=3)  # short: runs inside request handlers


def validate_email(email):
    """Validate email syntax AND confirm the domain can actually receive
    mail (MX/A record lookup), so a well-formed but made-up address like
    'name@fake123xyz.com' is rejected, not just malformed ones. Fails open
    (accepts the address) only when the DNS check itself errors out for a
    reason unrelated to deliverability, so a transient resolver hiccup on
    our end can't block a real user from submitting a form."""
    if not email:
        return False
    try:
        _validate_email_lib(email, check_deliverability=True, dns_resolver=_dns_resolver)
        return True
    except EmailNotValidError:
        return False


def sanitize_text(text, single_line=False, max_length=None):
    r"""Normalise free text from a user before it is stored.

    This is input hygiene, not output escaping: SQL is parameterised by the
    SQLAlchemy ORM and Jinja2 autoescapes every value on render, so ordinary
    punctuation is never dangerous here and is kept verbatim -- apostrophes,
    quotes, parentheses, & ; % +, emoji and non-ASCII letters (Ghanaian
    names, Twi "Ɛ ɛ ɔ") all survive. What it does:

    - coerces to str and normalises \r\n / \r line endings to \n
    - removes HTML tags/comments, keeping their text content
      ("<b>Amen</b>" -> "Amen")
    - removes control characters except \n and \t
    - trims trailing spaces on each line, collapses 3+ consecutive line
      breaks to one blank line, trims the ends
    - single_line=True: collapses all whitespace (newlines included) to
      single spaces -- for names, titles, subjects, emails
    - max_length: keeps at most that many characters of the cleaned result
    """
    if text is None:
        return ''
    text = str(text)
    if not text:
        return ''
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = HTML_TAG_PATTERN.sub('', text)
    text = CONTROL_CHARS_PATTERN.sub('', text)
    if single_line:
        text = ' '.join(text.split())
    else:
        text = '\n'.join(line.rstrip() for line in text.split('\n'))
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
    if max_length is not None:
        text = text[:max_length].rstrip()
    return text


def sanitize_multiline_text(text):
    """Same cleaning as sanitize_text, for fields where each line is a
    distinct item (e.g. one prayer point per line) rather than a paragraph.
    Each line is trimmed and blank lines are dropped."""
    lines = (line.strip() for line in sanitize_text(text).split('\n'))
    return '\n'.join(line for line in lines if line)


def is_youtube_url(url):
    """Only allow youtube.com/youtu.be URLs: this value gets embedded
    directly in an <iframe src>, so it must not accept arbitrary URLs."""
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in ('http', 'https') and parsed.netloc.lower() in YOUTUBE_HOSTS


def is_facebook_url(url):
    """Only allow facebook.com/fb.watch URLs: this value gets embedded in
    Facebook's keyless video-plugin iframe, so it must not accept arbitrary
    URLs. Not full API validation, just a domain/pattern check."""
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in ('http', 'https') and parsed.netloc.lower() in FACEBOOK_HOSTS


# Known file signatures ("magic bytes") for the audio formats this project
# accepts. Extension/MIME-type checks alone can be spoofed by renaming an
# arbitrary file; this verifies the actual file content.
_MP3_ID3_SIGNATURE = b'ID3'


def _looks_like_mp3_frame_sync(first_two_bytes):
    if len(first_two_bytes) < 2:
        return False
    return first_two_bytes[0] == 0xFF and (first_two_bytes[1] & 0xE0) == 0xE0


def _looks_like_mp4_ftyp(header_bytes):
    # ISO base media file format: bytes 4-7 spell out "ftyp".
    return len(header_bytes) >= 8 and header_bytes[4:8] == b'ftyp'


def is_valid_audio_file(file_storage):
    """Check the uploaded file's actual bytes look like MP3/MP4 audio,
    not just its filename extension. Reads a small header, then rewinds
    the stream so the caller can still .save() the full file afterward."""
    try:
        header = file_storage.stream.read(12)
    finally:
        file_storage.stream.seek(0)

    if not header:
        return False

    if header[:3] == _MP3_ID3_SIGNATURE:
        return True
    if _looks_like_mp3_frame_sync(header[:2]):
        return True
    if _looks_like_mp4_ftyp(header):
        return True
    return False


_IMAGE_SIGNATURES = (
    b'\xff\xd8\xff',        # JPEG
    b'\x89PNG\r\n\x1a\n',   # PNG
    b'GIF87a',               # GIF
    b'GIF89a',
)


def is_valid_image_file(file_storage):
    """Same idea as is_valid_audio_file, for avatar photo uploads."""
    try:
        header = file_storage.stream.read(8)
    finally:
        file_storage.stream.seek(0)

    if not header:
        return False
    return any(header.startswith(sig) for sig in _IMAGE_SIGNATURES)


def is_valid_pdf_file(file_storage):
    """Same idea again, for e-book uploads."""
    try:
        header = file_storage.stream.read(5)
    finally:
        file_storage.stream.seek(0)

    if not header:
        return False
    return header.startswith(b'%PDF-')


@cache.memoize(timeout=300)
def get_ebooks_by_category(category_slug):
    """Cached e-book reading-list query for the public /blog/worship,
    /blog/leadership and /blog/ebooks/<slug> pages. `category_slug` is an
    EbookCategory.slug ('worship', 'leadership', 'books', or any
    admin-added category), joined via Ebook.category_id, which replaced
    the old flat Ebook.category string column (kept, unused, per
    CLAUDE.md's no-DROP rule). Only the DB fetch is cached (not the
    rendered page), so the live per-request CSRF token in the page is
    never stale. Invalidated from app/admin.py's ebook add/edit/delete
    routes and app/admin_ebook_categories.py.

    joinedload(category_ref) matters here: the cached return value is the
    actual Ebook ORM objects (Flask-Caching keeps the Python objects
    across requests), and the DB session they came from is torn down at
    the end of every request. Without eager loading, a later request's
    template touching e.category_ref would try to lazy-load it on a
    detached instance and raise DetachedInstanceError; joinedload bakes
    the category into the same query so it's already populated before
    the object is cached."""
    from sqlalchemy.orm import joinedload
    from app.models import Ebook, EbookCategory
    return (Ebook.query.join(EbookCategory, Ebook.category_id == EbookCategory.id)
            .options(joinedload(Ebook.category_ref))
            .filter(EbookCategory.slug == category_slug)
            .order_by(Ebook.title.asc()).all())


def is_valid_photo_file(file_storage):
    """Magic-byte check for photo uploads that accept JPEG, PNG or WebP
    (member/admin testimony photos). WebP is a RIFF container whose bytes
    8-11 spell 'WEBP'."""
    try:
        header = file_storage.stream.read(12)
    finally:
        file_storage.stream.seek(0)

    if not header:
        return False
    if header.startswith(b'\xff\xd8\xff') or header.startswith(b'\x89PNG\r\n\x1a\n'):
        return True
    return header[:4] == b'RIFF' and header[8:12] == b'WEBP'


def static_webp_variant(static_relative_path):
    """Given a static/-relative image path (jpg/jpeg/png), return the
    static/-relative path of its .webp sibling if one exists on disk,
    else None. Used by templates to add a <picture><source type="image/
    webp"> only when a pre-generated or uploaded webp twin actually
    exists, so a missing sibling never breaks the page; registered as the
    Jinja global `static_webp_variant` (app/__init__.py). Any new upload
    saved as .webp by app/media.py needs no template change: this just
    returns the same path unchanged, and the caller skips the extra
    <source> since the img src is already a webp file."""
    if not static_relative_path or not isinstance(static_relative_path, str):
        return None
    root, ext = os.path.splitext(static_relative_path)
    if ext.lower() == '.webp':
        return None  # already webp; no separate source needed
    if ext.lower() not in ('.jpg', '.jpeg', '.png'):
        return None
    webp_relative = root + '.webp'
    try:
        abs_path = os.path.join(current_app.static_folder, webp_relative)
        return webp_relative if os.path.isfile(abs_path) else None
    except Exception:
        return None


@cache.memoize(timeout=300)
def get_testimonies(limit=None):
    """Cached query of APPROVED testimonies for /blog and /blog/testimonies.
    Pending/rejected member submissions are never public. Invalidated from
    the admin testimony routes (app/admin_manage.py)."""
    from app.models import Testimony
    query = Testimony.query.filter_by(status='approved').order_by(Testimony.created_at.desc())
    return query.limit(limit).all() if limit else query.all()
