import hashlib
import hmac
import uuid

from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for, current_app, Response
from app import db, cache, csrf, limiter
from app.models import (
    PrayerRequest, ContactMessage, NewsletterSubscriber, Giving,
    VideoSermon, AudioSermon, Devotion, Ebook, EbookCategory, EbookPurchase,
    Testimony, Member, Ministry, VolunteerApplication
)
from app.utils import (
    get_ebooks_by_category, get_testimonies, validate_email, sanitize_text as sanitize_input,
    round_member_stat, round_down_nearest,
)
from app.security import site_base_url, external_url
from app.email_utils import notify_church
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, date, timezone
from sqlalchemy import or_
from markupsafe import escape
import re

main_bp = Blueprint('main', __name__)
api_bp = Blueprint('api', __name__)

from app.site_settings import get_church_info, normalize_phone  # noqa: E402
from app.executives import get_published_executives  # noqa: E402
from app.ministries import get_published_ministries, get_published_ministry_by_slug  # noqa: E402

# Legacy static church data. The live values are admin-editable
# (/admin/site-settings, app/site_settings.py) and reach templates via
# get_church_info(); app/site_settings.py::DEFAULTS is the fallback.
# Kept for any old import of CHURCH_INFO; routes no longer render it.
CHURCH_INFO = {
    'name': 'Triumphant Assemblies of God (TAG)',
    'address': 'GPFH+9MW, Gbebu Rd, Accra, Ghana',
    'digital_address': 'GA-570-0529',
    'email': 'triumphantag@gmail.com',
    'phone': '0501116130',
    'service_times': [
        {'day': 'Sunday', 'times': ['7:00 AM', '9:30 AM']},
        {'day': 'Wednesday', 'times': ['6:00 PM']}
    ]
}

LEADERSHIP = [
    {
        'name': 'Rev. Rexford Peprah',
        'title': 'Senior Pastor',
        'bio': 'Rev. Rexford Peprah is a seasoned minister of the Gospel, dynamic leader, author, conference speaker, and church administrator with a passion for spiritual growth, leadership development, and transformational ministry. He holds a Master of Arts in Biblical Studies from Global University, USA, and an MBA in Finance from the University of Ghana, Legon.',
        'image': 'pastor.jpg'
    },
    {
        'name': 'Deacon James Larry Gordor',
        'title': 'Deacon of Hospitality & Church Secretary',
        'bio': 'Deacon James Larry Gordor is a dedicated servant of God and faithful leader at TAG, where he supports the smooth administration of the church and helps create a welcoming, orderly, and hospitable environment for members, visitors, and guests.',
        'image': 'deacon1.jpg'
    },
    {
        'name': 'Deacon Daniel Baah-Agyare',
        'title': 'Youth Ministry Liaison',
        'bio': 'Deacon Daniel Baah-Agyare is devoted to serving the church with humility, faithfulness, and dedication, supporting both the spiritual and administrative life of the ministry. He works closely with church leaders to promote unity and represent the interests of the youth ministry.',
        'image': 'deacon2.jpg'
    },
    {
        'name': 'Mrs. Evelyn Gbagbo',
        'title': 'Deaconess & Women\'s Ministry Liaison',
        'bio': 'Mrs. Evelyn Gbagbo is a devoted servant of God, committed church leader, and faithful member of the TAG Church Board. She plays a key role in facilitating, organizing, and administering the Children\'s Ministry and serves as the Church Treasurer.',
        'image': 'deaconess.jpg'
    }
]

# ============ MAIN ROUTES ============

# Sermons have no per-sermon thumbnail (video/audio sermon forms only take
# a title/preacher/date/message, never an image) — the "Recent messages"
# band on the home page keeps the three decorative sermon photos it always
# had, cycling them across whichever sermons are actually most recent.
RECENT_SERMON_IMAGES = [
    'content/sermon-preacher-pulpit.jpg',
    'content/sermon-preacher-mic.jpg',
    'content/reading-bible-cross.jpg',
]


def _recent_sermons(limit=3):
    """Most recent sermons across video and audio, newest first."""
    candidates = (
        [{'title': v.title, 'preacher': v.preacher, 'message': v.message,
          'sermon_date': v.sermon_date, 'kind': 'video'}
         for v in VideoSermon.query.order_by(VideoSermon.sermon_date.desc()).limit(limit).all()]
        + [{'title': a.title, 'preacher': a.preacher, 'message': a.message,
            'sermon_date': a.sermon_date, 'kind': 'audio'}
           for a in AudioSermon.query.order_by(AudioSermon.sermon_date.desc()).limit(limit).all()]
    )
    recent = sorted(candidates, key=lambda s: s['sermon_date'], reverse=True)[:limit]
    for i, sermon in enumerate(recent):
        sermon['image'] = RECENT_SERMON_IMAGES[i % len(RECENT_SERMON_IMAGES)]
        message = sermon.get('message') or ''
        sermon['message'] = (message[:109] + '…') if len(message) > 110 else message
    return recent


@main_bp.route('/')
def index():
    """Home page. The "Church in numbers" stats band is computed here
    (see CLAUDE.md Part C): Members and Years of service are real figures
    rounded DOWN for display (app/utils.py::round_member_stat /
    round_down_nearest) so the count-up animation (data-counter, see
    static/js/main.js) always lands on a clean number; Active ministries
    is the live published-Ministry count (no rounding); Souls won stays a
    plain admin-typed site setting (church_info.souls_won)."""
    church_info = get_church_info()

    member_count = Member.query.filter_by(is_active_member=True).count()
    members_stat = round_member_stat(member_count)
    # Below 100 the stat is the exact count, not a rounded floor, so a
    # trailing "+" would wrongly imply "at least this many". (Comparing
    # members_stat to member_count isn't enough: a real count that's
    # already a round number, e.g. exactly 1000, would wrongly look
    # "exact" even though it's still in the rounded-floor regime.)
    members_stat_exact = member_count < 100

    try:
        founded_year = int(church_info.get('founded_year') or 0)
    except (TypeError, ValueError):
        founded_year = 0
    years_of_service = max(datetime.now().year - founded_year, 0) if founded_year else 0
    years_stat = years_of_service if years_of_service < 10 else round_down_nearest(years_of_service, 10)
    years_stat_exact = years_of_service < 10

    active_ministries = Ministry.query.filter_by(is_published=True).count()

    return render_template(
        'public/index.html', church_info=church_info,
        members_stat=members_stat, members_stat_display=f'{members_stat:,}',
        members_stat_exact=members_stat_exact,
        years_stat=years_stat, years_stat_exact=years_stat_exact, active_ministries=active_ministries,
        recent_sermons=_recent_sermons(),
        preview_ministries=get_published_ministries()[:3],
    )

@main_bp.route('/about')
def about():
    """About page"""
    vision = "To be a thriving, Spirit-empowered community that mirrors the first church: deeply rooted in God's presence, committed to genuine fellowship, and actively expanding God's Kingdom in our community and beyond."
    mission = "To lead individuals into a life-changing relationship with Jesus Christ, nurture them in faith and community, and equip them to serve with purpose."
    purpose = "To glorify God by becoming a beacon of hope, a center for spiritual growth, and a catalyst for transformative love in our families, community, and nation."
    
    core_values = [
        'Christ Above All: Making Jesus the undisputed center of our lives and decisions.',
        'Rooted in Truth: Living with integrity, guided by the authority of Scripture.',
        'One in Fellowship: Pursuing unity and celebrating diversity as one family in Christ.',
        'Generous in Service: Loving our neighbors through compassionate action and community impact.',
        'Driven by Excellence: Honoring God with our best in everything we do.',
        'Empowering Every Leader: Developing disciples to fulfill their God-given purpose.',
        'Building to Last: Stewarding resources for generational impact and a lasting legacy.'
    ]
    
    return render_template('public/about.html', 
                         vision=vision, 
                         mission=mission, 
                         purpose=purpose,
                         core_values=core_values,
                         leadership=LEADERSHIP,
                         executives=get_published_executives(),
                         church_info=get_church_info())

@main_bp.route('/ministries')
def ministries():
    """Ministries page: published Ministry rows, admin-ordered
    (app/ministries.py::get_published_ministries, cached dicts)."""
    return render_template('public/ministries.html', ministries=get_published_ministries(),
                           church_info=get_church_info())


@main_bp.route('/ministries/<slug>')
def ministry_detail(slug):
    """"Know more" page for one published ministry."""
    from flask import abort
    ministry = get_published_ministry_by_slug(slug)
    if ministry is None:
        abort(404)
    return render_template('public/ministry_detail.html', ministry=ministry, church_info=get_church_info())


@main_bp.route('/volunteer')
def volunteer():
    """Volunteer signup page. Published ministries fill the "which
    ministry" dropdown (same get_published_ministries() the Contact page's
    Subject dropdown uses, see CLAUDE.md Part B); the chosen ministry is
    pre-selected client-side from ?ministry=<slug>... (a "Volunteer in
    this ministry" link from a ministry's "know more" page), same pattern
    as static/js/main.js::initializeContactPageButtons but its own init
    function (initializeVolunteerPageButtons)."""
    return render_template('public/volunteer.html', church_info=get_church_info(),
                           ministries=get_published_ministries())

@main_bp.route('/sermons')
def sermons():
    """Sermons page"""
    video_sermons = VideoSermon.query.order_by(VideoSermon.sermon_date.desc()).all()
    audio_sermons = AudioSermon.query.order_by(AudioSermon.sermon_date.desc()).all()
    return render_template(
        'public/sermons.html',
        video_sermons=video_sermons,
        audio_sermons=audio_sermons,
        church_info=get_church_info()
    )

@main_bp.route('/events')
def events():
    """Events page. Only published events; upcoming = starts now or later
    (soonest first), past = already started (most recent first, capped)."""
    from app.models import Event
    now = datetime.now()
    published = Event.query.filter(Event.is_published.is_(True))
    upcoming_events = published.filter(Event.start_at >= now).order_by(Event.start_at.asc()).all()
    past_events = published.filter(Event.start_at < now).order_by(Event.start_at.desc()).limit(12).all()
    return render_template(
        'public/events.html',
        upcoming_events=upcoming_events,
        past_events=past_events,
        church_info=get_church_info()
    )

GALLERY_PHOTOS_PER_PAGE = 24
GALLERY_VIDEOS_PER_PAGE = 9


@main_bp.route('/gallery')
def gallery():
    """Public Gallery: published photos (filterable by album) and videos,
    each paginated on its own query param. Managed in /admin/gallery."""
    from app.models import GalleryPhoto, GalleryVideo
    album = (request.args.get('album') or '').strip()[:100]
    photo_q = GalleryPhoto.query.filter(GalleryPhoto.is_published.is_(True))
    albums = [row[0] for row in (
        db.session.query(GalleryPhoto.album)
        .filter(GalleryPhoto.is_published.is_(True), GalleryPhoto.album.isnot(None), GalleryPhoto.album != '')
        .distinct().order_by(GalleryPhoto.album.asc()).all()
    )]
    if album and album in albums:
        photo_q = photo_q.filter(GalleryPhoto.album == album)
    else:
        album = ''
    photos = photo_q.order_by(GalleryPhoto.created_at.desc(), GalleryPhoto.id.desc()).paginate(
        page=max(request.args.get('photos_page', 1, type=int) or 1, 1),
        per_page=GALLERY_PHOTOS_PER_PAGE, error_out=False)
    videos = (GalleryVideo.query.filter(GalleryVideo.is_published.is_(True))
              .order_by(GalleryVideo.created_at.desc(), GalleryVideo.id.desc())
              .paginate(page=max(request.args.get('videos_page', 1, type=int) or 1, 1),
                        per_page=GALLERY_VIDEOS_PER_PAGE, error_out=False))
    return render_template('public/gallery.html', photos=photos, videos=videos,
                           albums=albums, album=album, church_info=get_church_info())

@main_bp.route('/blog')
def blog():
    """Blog / daily devotion page"""
    requested_date = request.args.get('date')
    if requested_date:
        try:
            parsed_date = datetime.strptime(requested_date, '%Y-%m-%d').date()
        except ValueError:
            parsed_date = None
        devotion = Devotion.query.filter_by(devotion_date=parsed_date).first() if parsed_date else None
        if not devotion:
            devotion = Devotion.query.order_by(Devotion.devotion_date.desc()).first()
    else:
        devotion = Devotion.query.order_by(Devotion.devotion_date.desc()).first()

    past_devotions = Devotion.query.order_by(Devotion.devotion_date.desc()).limit(10).all()
    recent_testimonies = get_testimonies(limit=8)

    return render_template(
        'public/blog.html',
        devotion=devotion,
        past_devotions=past_devotions,
        recent_testimonies=recent_testimonies,
        church_info=get_church_info()
    )


@main_bp.route('/blog/devotionals')
def blog_devotionals():
    """Full devotion archive — every devotion ever posted, paginated."""
    page = request.args.get('page', 1, type=int)
    pagination = Devotion.query.order_by(Devotion.devotion_date.desc()).paginate(
        page=page, per_page=5, error_out=False
    )
    return render_template(
        'public/blog_devotionals.html',
        pagination=pagination,
        devotions=pagination.items,
        church_info=get_church_info()
    )


def _render_ebook_category_page(slug):
    """Shared renderer for /blog/worship, /blog/leadership and the
    data-driven /blog/ebooks/<slug> (any other admin-added EbookCategory,
    e.g. the owner-requested "Books"). Category chips are read fresh from
    get_active_categories() (cached, invalidated on admin save) so a newly
    added category shows up immediately without a code change."""
    from flask import abort
    from app.ebook_categories import get_active_categories
    categories = get_active_categories()
    category = next((c for c in categories if c['slug'] == slug), None)
    if category is None:
        abort(404)
    ebooks = get_ebooks_by_category(slug)

    from flask_login import current_user
    purchased_ids = set()
    if current_user.is_authenticated and isinstance(current_user, Member):
        purchased_ids = {
            row.ebook_id for row in
            EbookPurchase.query.filter_by(member_id=current_user.id, status='completed').all()
        }

    return render_template(
        'public/blog_ebooks.html', ebooks=ebooks, category=slug,
        category_obj=category, categories=categories, purchased_ids=purchased_ids,
        church_info=get_church_info()
    )


@main_bp.route('/blog/worship')
def blog_worship():
    """Worship reading list. Kept at its own URL (sitemap, old links) even
    though the category itself is now admin-managed like any other."""
    return _render_ebook_category_page('worship')


@main_bp.route('/blog/leadership')
def blog_leadership():
    """Leadership reading list. Same note as blog_worship above."""
    return _render_ebook_category_page('leadership')


@main_bp.route('/blog/ebooks/<slug>')
def blog_ebook_category(slug):
    """Generic reading-list page for any admin-added EbookCategory (e.g.
    "Books"). 'worship'/'leadership' redirect to their own dedicated URLs
    above instead of rendering twice under two paths."""
    if slug == 'worship':
        return redirect(url_for('main.blog_worship'))
    if slug == 'leadership':
        return redirect(url_for('main.blog_leadership'))
    return _render_ebook_category_page(slug)


@main_bp.route('/blog/testimonies')
def blog_testimonies():
    """Member testimonies (approved only) + the member submission form."""
    from app.testimony_submit import TestimonySubmitForm
    testimonies = get_testimonies()
    return render_template('public/blog_testimonies.html', testimonies=testimonies,
                           form=TestimonySubmitForm(), church_info=get_church_info())


DEVOTIONAL_SEARCH_KEYWORDS = {'devotional', 'devotionals', 'devotion', 'devotions'}
WORSHIP_SEARCH_KEYWORDS = {'worship'}
LEADERSHIP_SEARCH_KEYWORDS = {'leadership'}
TESTIMONY_SEARCH_KEYWORDS = {'testimonial', 'testimonials', 'testimony', 'testimonies'}


@main_bp.route('/blog/search')
def blog_search():
    """Unified search across devotions, e-books, and testimonies, used by
    the blog sidebar's search box. Typing a bare category name (e.g.
    "worship") lists everything in that category; anything else does a
    free-text match across each type's title/author/content fields."""
    query = request.args.get('q', '').strip()
    normalized = query.lower()

    devotions, ebooks, testimonies, category_label = [], [], [], None

    if not query:
        pass
    elif normalized in DEVOTIONAL_SEARCH_KEYWORDS:
        devotions = Devotion.query.order_by(Devotion.devotion_date.desc()).all()
        category_label = 'devotional'
    elif normalized in WORSHIP_SEARCH_KEYWORDS:
        ebooks = get_ebooks_by_category('worship')
        category_label = 'worship'
    elif normalized in LEADERSHIP_SEARCH_KEYWORDS:
        ebooks = get_ebooks_by_category('leadership')
        category_label = 'leadership'
    elif normalized in TESTIMONY_SEARCH_KEYWORDS:
        testimonies = get_testimonies()
        category_label = 'testimonies'
    else:
        like_pattern = f'%{query}%'
        devotions = Devotion.query.filter(
            or_(
                Devotion.title.ilike(like_pattern),
                Devotion.quote.ilike(like_pattern),
                Devotion.quote_theme.ilike(like_pattern),
                Devotion.reflection.ilike(like_pattern),
                Devotion.writer_name.ilike(like_pattern),
            )
        ).order_by(Devotion.devotion_date.desc()).all()

        ebooks = Ebook.query.filter(
            or_(
                Ebook.title.ilike(like_pattern),
                Ebook.author.ilike(like_pattern),
                Ebook.summary.ilike(like_pattern),
            )
        ).order_by(Ebook.title.asc()).all()

        testimonies = Testimony.query.filter(
            Testimony.status == 'approved',
            or_(
                Testimony.name.ilike(like_pattern),
                Testimony.testimony.ilike(like_pattern),
            )
        ).order_by(Testimony.created_at.desc()).all()

    return render_template(
        'public/blog_search.html',
        query=query,
        category_label=category_label,
        devotions=devotions,
        ebooks=ebooks,
        testimonies=testimonies,
        church_info=get_church_info()
    )


@main_bp.route('/contact')
def contact():
    """Contact page. Published ministries are added to the Subject dropdown
    so it stays in sync with the admin-managed list (see CLAUDE.md Part B);
    the chosen value is pre-selected client-side from ?subject=... (see
    static/js/main.js::initializeContactPageButtons)."""
    return render_template('public/contact.html', church_info=get_church_info(),
                           ministries=get_published_ministries())

@main_bp.route('/giving')
def giving():
    """Offering page. Paystack keys are read at request time (dashboard >
    .env); without both keys the page shows a friendly "being set up"
    note instead of a form whose button can't work."""
    from app import paystack_client
    pk = paystack_client.public_key()
    return render_template('public/offering.html', church_info=get_church_info(),
                           paystack_public_key=pk,
                           giving_enabled=bool(pk and paystack_client.secret_key()))

PAYSTACK_REFERENCE_RE = re.compile(r'[A-Za-z0-9_-]{1,100}')
GIVING_TYPE_LABELS = {
    'tithe': 'Tithe', 'offering': 'Offering', 'missions': 'Missions',
    'building_fund': 'Building Fund', 'other': 'Other',
}


def _accra_time(dt):
    """created_at is stored as naive UTC. Accra is UTC+0 year-round (no
    DST), but convert properly so this stays right if that ever changes."""
    if not dt:
        return None
    from datetime import timezone
    try:
        from zoneinfo import ZoneInfo
        return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Africa/Accra'))
    except Exception:
        return dt.replace(tzinfo=timezone.utc)


@main_bp.route('/giving/thank-you')
@limiter.limit('30 per minute;300 per hour')
def giving_thank_you():
    """Thank-you / receipt page the giving form redirects to after the
    Paystack popup. Looked up by the (uuid4, unguessable) Paystack reference.
    The template only ever receives the `gift` dict below: first name,
    amount, fund, date, status and reference. Never the email, full name
    or member record. Unknown and malformed references render the same
    generic state so the page can't be used to probe references."""
    reference = request.args.get('reference', '').strip()
    donation = None
    if PAYSTACK_REFERENCE_RE.fullmatch(reference):
        donation = Giving.query.filter_by(paystack_reference=reference).first()

    gift = None
    status = 'unknown'
    if donation:
        status = donation.status if donation.status in ('completed', 'pending') else 'failed'
        name_parts = (donation.donor_name or '').strip().split()
        gift = {
            'first_name': name_parts[0][:40] if name_parts else None,
            'amount': donation.amount,
            'fund': GIVING_TYPE_LABELS.get(donation.giving_type,
                                           (donation.giving_type or '').replace('_', ' ').title()),
            'given_at': _accra_time(donation.created_at),
            'reference': donation.paystack_reference,
        }

    response = Response(render_template(
        'public/payment_received.html',
        gift=gift, status=status, church_info=get_church_info()
    ))
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response

@main_bp.route('/privacy-policy')
def privacy_policy():
    """Privacy policy page"""
    return render_template('public/privacy_policy.html', church_info=get_church_info())

@main_bp.route('/terms-and-conditions')
def terms():
    """Terms and conditions page"""
    return render_template('public/terms.html', church_info=get_church_info())


# AI crawlers/scrapers that respect robots.txt (mainly ones used to collect
# training data, not the assistant-browsing bots that fetch a page a human
# asked them to). Blocked outright, separately from the general "allow
# search engines" group below. This only stops well-behaved bots that
# honor robots.txt — it is not real enforcement; a bot that ignores this
# file needs blocking at the edge (e.g. Cloudflare's Bot Management /
# "AI Scrapers and Crawlers" toggle, once the domain is actually proxied
# through Cloudflare — see CLAUDE.md).
AI_CRAWLER_USER_AGENTS = [
    "GPTBot", "ChatGPT-User", "CCBot", "Google-Extended", "anthropic-ai",
    "ClaudeBot", "Claude-Web", "PerplexityBot", "Bytespider", "Diffbot",
    "Omgili", "Omgilibot", "FacebookBot", "Amazonbot", "cohere-ai",
    "Applebot-Extended", "Meta-ExternalAgent", "Timpibot", "ImagesiftBot",
]


@main_bp.route('/favicon.ico')
def favicon_ico():
    """Browsers/crawlers probe /favicon.ico at the root regardless of the
    <link rel="icon"> tag in <head> — redirect to the real static file
    instead of letting that 404."""
    return redirect(url_for('static', filename='favicon.ico'), code=301)


@main_bp.route('/robots.txt')
@cache.cached(timeout=3600)
def robots_txt():
    """Allow public pages, keep auth/dashboard areas out of the crawl, and
    ask known AI training-data crawlers to stay out entirely."""
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /members/",
        "Disallow: /blog/search",
        "",
    ]
    for ua in AI_CRAWLER_USER_AGENTS:
        lines += [f"User-agent: {ua}", "Disallow: /", ""]
    lines.append(f"Sitemap: {site_base_url()}/sitemap.xml")
    return Response("\n".join(lines) + "\n", mimetype='text/plain')


@main_bp.route('/sitemap.xml')
@cache.cached(timeout=3600)
def sitemap_xml():
    """Dynamically generated. Absolute URLs come from SITE_URL (falls back
    to the request root only in development), never the Host header — this
    response is cached, so a forged Host would otherwise poison it."""
    base = site_base_url()
    latest_devotion = Devotion.query.order_by(Devotion.devotion_date.desc()).first()
    devotion_lastmod = latest_devotion.devotion_date.isoformat() if latest_devotion else None

    pages = [
        {'loc': url_for('main.index'), 'changefreq': 'weekly', 'priority': '1.0'},
        {'loc': url_for('main.about'), 'changefreq': 'monthly', 'priority': '0.6'},
        {'loc': url_for('main.ministries'), 'changefreq': 'monthly', 'priority': '0.6'},
        {'loc': url_for('main.sermons'), 'changefreq': 'weekly', 'priority': '0.8'},
        {'loc': url_for('main.events'), 'changefreq': 'weekly', 'priority': '0.6'},
        {'loc': url_for('main.gallery'), 'changefreq': 'weekly', 'priority': '0.6'},
        {'loc': url_for('main.volunteer'), 'changefreq': 'monthly', 'priority': '0.5'},
        {'loc': url_for('main.blog'), 'changefreq': 'daily', 'priority': '0.9', 'lastmod': devotion_lastmod},
        {'loc': url_for('main.blog_devotionals'), 'changefreq': 'daily', 'priority': '0.7', 'lastmod': devotion_lastmod},
        {'loc': url_for('main.blog_worship'), 'changefreq': 'monthly', 'priority': '0.5'},
        {'loc': url_for('main.blog_leadership'), 'changefreq': 'monthly', 'priority': '0.5'},
        {'loc': url_for('main.blog_testimonies'), 'changefreq': 'monthly', 'priority': '0.5'},
        {'loc': url_for('main.contact'), 'changefreq': 'yearly', 'priority': '0.5'},
        {'loc': url_for('main.giving'), 'changefreq': 'monthly', 'priority': '0.7'},
        {'loc': url_for('main.privacy_policy'), 'changefreq': 'yearly', 'priority': '0.3'},
        {'loc': url_for('main.terms'), 'changefreq': 'yearly', 'priority': '0.3'},
    ]

    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for page in pages:
        xml_parts.append('<url>')
        xml_parts.append(f"<loc>{base}{page['loc']}</loc>")
        if page.get('lastmod'):
            xml_parts.append(f"<lastmod>{page['lastmod']}</lastmod>")
        xml_parts.append(f"<changefreq>{page['changefreq']}</changefreq>")
        xml_parts.append(f"<priority>{page['priority']}</priority>")
        xml_parts.append('</url>')
    xml_parts.append('</urlset>')

    return Response('\n'.join(xml_parts), mimetype='application/xml')


def _ics_escape(text):
    """Escape a value for one RFC 5545 line: backslash, comma and
    semicolon are structural; newlines become the literal two-char '\\n'."""
    return (text or '').replace('\\', '\\\\').replace(';', '\\;') \
        .replace(',', '\\,').replace('\n', '\\n')


def _ics_dt(dt):
    """Format a naive DB datetime as a UTC floating-point VALUE for
    RFC 5545 (DTSTART/DTEND/DTSTAMP). Accra (Africa/Accra) is UTC+0
    year-round, so these naive values are already UTC — no conversion
    needed, unlike most timezones."""
    return dt.strftime('%Y%m%dT%H%M%SZ')


def _event_to_vevent(event):
    """One VEVENT block for `event` (an Event row). Shared by the
    single-event download and the combined feed below."""
    lines = [
        'BEGIN:VEVENT',
        f'UID:event-{event.id}@{site_base_url().split("://")[-1]}',
        f'DTSTAMP:{_ics_dt(datetime.utcnow())}',
        f'DTSTART:{_ics_dt(event.start_at)}',
    ]
    if event.end_at:
        lines.append(f'DTEND:{_ics_dt(event.end_at)}')
    lines.append(f'SUMMARY:{_ics_escape(event.title)}')
    if event.description:
        lines.append(f'DESCRIPTION:{_ics_escape(event.description)}')
    if event.location:
        lines.append(f'LOCATION:{_ics_escape(event.location)}')
    lines.append(f'URL:{external_url("main.events")}')
    lines.append('END:VEVENT')
    return lines


def _ics_calendar(vevent_blocks):
    lines = [
        'BEGIN:VCALENDAR',
        'VERSION:2.0',
        'PRODID:-//Triumphant Assemblies of God//Events//EN',
        'CALSCALE:GREGORIAN',
    ]
    for block in vevent_blocks:
        lines.extend(block)
    lines.append('END:VCALENDAR')
    # RFC 5545 requires CRLF line endings.
    return '\r\n'.join(lines) + '\r\n'


@main_bp.route('/events/<int:event_id>.ics')
def event_ics(event_id):
    """Single-event calendar download ("Add to calendar" on /events) —
    works with Apple Calendar, Google Calendar, Outlook, etc."""
    from app.models import Event
    event = Event.query.filter_by(id=event_id, is_published=True).first_or_404()
    if not event.start_at:
        from flask import abort
        abort(404)
    body = _ics_calendar([_event_to_vevent(event)])
    return Response(body, mimetype='text/calendar', headers={
        'Content-Disposition': f'attachment; filename="event-{event.id}.ics"'
    })


@main_bp.route('/events.ics')
@cache.cached(timeout=900)
def events_ics():
    """Subscribable combined feed of every published upcoming event — add
    this URL in Google Calendar / Apple Calendar as an external calendar
    subscription to keep it in sync automatically."""
    from app.models import Event
    now = datetime.now()
    events = (Event.query.filter(Event.is_published.is_(True), Event.start_at >= now)
              .order_by(Event.start_at.asc()).all())
    body = _ics_calendar([_event_to_vevent(e) for e in events])
    return Response(body, mimetype='text/calendar')


@main_bp.route('/sermons.rss')
@cache.cached(timeout=900)
def sermons_rss():
    """RSS 2.0 feed of the most recent sermons (video + audio combined),
    newest first — lets anyone follow new sermons in a feed reader/podcast
    app instead of checking /sermons manually."""
    base = site_base_url()
    videos = VideoSermon.query.order_by(VideoSermon.sermon_date.desc()).limit(20).all()
    audios = AudioSermon.query.order_by(AudioSermon.sermon_date.desc()).limit(20).all()
    items = sorted(
        [('video', v) for v in videos] + [('audio', a) for a in audios],
        key=lambda pair: pair[1].sermon_date, reverse=True
    )[:30]

    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0">',
        '<channel>',
        '<title>Triumphant Assemblies of God (TAG) - Sermons</title>',
        f'<link>{base}{url_for("main.sermons")}</link>',
        '<description>Latest video and audio sermons from Triumphant Assemblies of God, Accra.</description>',
    ]
    for kind, s in items:
        link = s.youtube_url if kind == 'video' else f'{base}{url_for("static", filename=s.audio_path)}'
        guid = f'{kind}-sermon-{s.id}'
        desc_bits = [f'Preacher: {s.preacher}']
        if s.message:
            desc_bits.append(s.message)
        pub_date = datetime.combine(s.sermon_date, datetime.min.time())
        xml_parts.append('<item>')
        xml_parts.append(f'<title>{escape(s.title)}</title>')
        xml_parts.append(f'<link>{escape(link)}</link>')
        xml_parts.append(f'<guid isPermaLink="false">{guid}</guid>')
        xml_parts.append(f'<description>{escape(" - ".join(desc_bits))}</description>')
        xml_parts.append(f'<pubDate>{pub_date.strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>')
        xml_parts.append('</item>')
    xml_parts.append('</channel>')
    xml_parts.append('</rss>')
    return Response('\n'.join(xml_parts), mimetype='application/rss+xml')


# ============ API ROUTES ============

@api_bp.route('/prayer-request', methods=['POST'])
@limiter.limit('3 per minute;15 per hour')
def prayer_request():
    """Handle prayer request submissions"""
    try:
        data = request.get_json(silent=True) or {}

        name = sanitize_input(data.get('name', ''), single_line=True, max_length=255)
        email = sanitize_input(data.get('email', ''), single_line=True, max_length=255)
        topic = sanitize_input(data.get('topic', ''), single_line=True, max_length=255)
        message = sanitize_input(data.get('message', ''))

        if not all([name, email, topic, message]):
            return jsonify({'success': False, 'message': 'All fields are required'}), 400

        if not validate_email(email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address',
                            'field': 'email'}), 400

        if len(message) < 10:
            return jsonify({'success': False, 'message': 'Message must be at least 10 characters',
                            'field': 'message'}), 400

        db.session.add(PrayerRequest(name=name, email=email, topic=topic, message=message))
        db.session.commit()

        # Best-effort alert to MAIL_NOTIFY_TO (no-op if unset; sent in the
        # background, never raises). Privacy: no name, contact details,
        # topic or prayer text in the email — only a link to the dashboard.
        notify_church(
            'New prayer request', 'New prayer request',
            [('Received', datetime.now(timezone.utc).strftime('%d %b %Y, %H:%M UTC'))],
            paragraphs=['A new prayer request was received on the church website. '
                        'Sign in to the admin dashboard to read it.'],
            cta_label='View prayer requests',
            cta_url=external_url('admin.prayer_requests_list'),
            category='prayer_request',
        )

        return jsonify({'success': True, 'message': 'Prayer request submitted successfully'}), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'prayer_request error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


@api_bp.route('/contact-form', methods=['POST'])
@limiter.limit('3 per minute;15 per hour')
def contact_form():
    """Handle contact form submissions"""
    try:
        data = request.get_json(silent=True) or {}

        name = sanitize_input(data.get('name', ''), single_line=True, max_length=255)
        email = sanitize_input(data.get('email', ''), single_line=True, max_length=255)
        # Phone is optional, but a non-empty value has to actually look like
        # one — stored in E.164 ('+233501116130', fits VARCHAR(20)), same
        # normalizer used to send SMS (app/forms.py::phone_number_validator),
        # so a number that fails here could never be texted anyway.
        phone_raw = sanitize_input(data.get('phone', ''), single_line=True, max_length=40)
        phone = normalize_phone(phone_raw) if phone_raw else None
        subject = sanitize_input(data.get('subject', ''), single_line=True, max_length=255)
        message = sanitize_input(data.get('message', ''))

        if not all([name, email, subject, message]):
            return jsonify({'success': False, 'message': 'All fields are required'}), 400

        if not validate_email(email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address',
                            'field': 'email'}), 400

        if phone_raw and not phone:
            return jsonify({'success': False,
                            'message': 'Enter a valid phone number, e.g. 050 111 6130 or +233 50 111 6130.',
                            'field': 'phone'}), 400

        if len(message) < 10:
            return jsonify({'success': False, 'message': 'Message must be at least 10 characters',
                            'field': 'message'}), 400

        db.session.add(ContactMessage(name=name, email=email, phone=phone, subject=subject, message=message))
        db.session.commit()

        # Best-effort alert to MAIL_NOTIFY_TO (no-op if unset; sent in the
        # background, never raises).
        notify_church(
            f'New contact message: {subject}'[:150], 'New contact message',
            [('Name', name), ('Email', email), ('Phone', phone or '-'),
             ('Subject', subject), ('Message', message)],
            reply_to=email, category='contact_message',
        )

        return jsonify({'success': True, 'message': 'Message sent successfully'}), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'contact_form error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


@api_bp.route('/volunteer-form', methods=['POST'])
@limiter.limit('3 per minute;15 per hour')
def volunteer_form():
    """Handle /volunteer form submissions. Same validation shape as
    contact_form above: name + email required, email format-checked,
    phone normalised to E.164 when possible. 'ministry' is a published
    Ministry's slug or 'other' ("Other / not sure yet", stored as NULL)."""
    try:
        data = request.get_json(silent=True) or {}

        full_name = sanitize_input(data.get('full_name', ''), single_line=True, max_length=255)
        email = sanitize_input(data.get('email', ''), single_line=True, max_length=255)
        phone_raw = sanitize_input(data.get('phone', ''), single_line=True, max_length=40)
        phone = normalize_phone(phone_raw) if phone_raw else None
        ministry_slug = sanitize_input(data.get('ministry', ''), single_line=True, max_length=255)
        availability_note = sanitize_input(data.get('availability_note', ''))
        message = sanitize_input(data.get('message', ''))

        if not all([full_name, email]):
            return jsonify({'success': False, 'message': 'Name and email are required'}), 400

        if not validate_email(email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address'}), 400

        if phone_raw and not phone:
            return jsonify({'success': False,
                            'message': 'Enter a valid phone number, e.g. 050 111 6130 or +233 50 111 6130.'}), 400

        ministry_id = None
        if ministry_slug and ministry_slug != 'other':
            ministry = Ministry.query.filter_by(slug=ministry_slug, is_published=True).first()
            ministry_id = ministry.id if ministry else None

        db.session.add(VolunteerApplication(
            full_name=full_name, email=email, phone=phone or None, ministry_id=ministry_id,
            availability_note=availability_note or None, message=message or None,
        ))
        db.session.commit()

        return jsonify({'success': True,
                        'message': "Thank you for offering to serve! We'll be in touch soon."}), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'volunteer_form error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


@api_bp.route('/newsletter', methods=['POST'])
@limiter.limit('3 per minute;10 per hour')
def newsletter():
    """Handle newsletter signup"""
    try:
        data = request.get_json(silent=True) or {}
        email = sanitize_input(data.get('email', ''), single_line=True, max_length=255)

        if not email:
            return jsonify({'success': False, 'message': 'Email is required'}), 400

        if not validate_email(email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address'}), 400

        # Same answer whether or not the address was already subscribed, so
        # this endpoint can't be used to test who is on the mailing list.
        if not NewsletterSubscriber.query.filter_by(email=email).first():
            db.session.add(NewsletterSubscriber(email=email))
            db.session.commit()

        return jsonify({'success': True, 'message': "You're subscribed to our newsletter"}), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'newsletter error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


# ============ GIVING / PAYSTACK ============

VALID_GIVING_TYPES = {'tithe', 'offering', 'missions', 'building_fund', 'other'}
MIN_GIVING_AMOUNT = Decimal('1.00')
MAX_GIVING_AMOUNT = Decimal('100000.00')
GIVING_CURRENCY = 'GHS'
# Paystack transaction statuses that are final failures. Anything else that
# isn't 'success' (ongoing, pending, processing, queued, API errors) may still
# succeed, so it must NOT mark the donation failed.
PAYSTACK_FINAL_FAILURE_STATUSES = {'failed', 'abandoned', 'reversed'}


def _expected_kobo(donation):
    return int((Decimal(donation.amount) * 100).to_integral_value(rounding=ROUND_HALF_UP))


@api_bp.route('/giving/init', methods=['POST'])
@limiter.limit('5 per minute;20 per hour')
def giving_init():
    """
    Step 1 of the Paystack flow: create a pending Giving row server-side
    (never trusting a client-supplied 'amount already paid' claim) and hand
    back a reference for the browser to open the Paystack popup with.
    """
    try:
        # Keys read at call time (dashboard > .env); see app/paystack_client.py.
        from app import paystack_client
        public_key = paystack_client.public_key()
        if not (public_key and paystack_client.secret_key()):
            return jsonify({'success': False,
                            'message': 'Online giving is being set up. Please try again later.'}), 503

        data = request.get_json(silent=True) or {}

        giving_type = sanitize_input(data.get('giving_type', ''), single_line=True)
        donor_name = sanitize_input(data.get('donor_name', ''), single_line=True, max_length=255)
        donor_email = sanitize_input(data.get('donor_email', ''), single_line=True, max_length=255)

        if giving_type not in VALID_GIVING_TYPES:
            return jsonify({'success': False, 'message': 'Invalid giving type'}), 400

        if not all([donor_name, donor_email]):
            return jsonify({'success': False, 'message': 'All fields are required'}), 400

        if not validate_email(donor_email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address'}), 400

        try:
            amount = Decimal(str(data.get('amount')).strip()).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if not amount.is_finite() or amount < MIN_GIVING_AMOUNT or amount > MAX_GIVING_AMOUNT:
                raise ValueError
        except (TypeError, ValueError, InvalidOperation):
            return jsonify({
                'success': False,
                'message': f'Please enter an amount between GH₵{MIN_GIVING_AMOUNT} and GH₵{MAX_GIVING_AMOUNT:,}'
            }), 400

        from flask_login import current_user
        from app.models import Member

        reference = uuid.uuid4().hex
        donation = Giving(
            amount=amount,
            giving_type=giving_type,
            donor_name=donor_name,
            donor_email=donor_email,
            paystack_reference=reference,
            status='pending',
            member_id=current_user.id if current_user.is_authenticated and isinstance(current_user, Member) else None
        )
        db.session.add(donation)
        db.session.commit()

        return jsonify({
            'success': True,
            'reference': reference,
            # The stored (quantized) amount — what Paystack must charge.
            'amount': float(donation.amount),
            'email': donor_email,
            'public_key': public_key
        }), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'giving_init error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


def _set_donation_status_once(donation_id, new_status, from_statuses=('pending',)):
    """Atomically flip a donation's status with a single conditional UPDATE,
    instead of a Python-level read-then-write. This is what makes it safe
    for the client-triggered /paystack/verify call and the /paystack/webhook
    call to race each other (or either to be retried/duplicated) without
    ever double-processing or clobbering an already-completed donation back
    to 'failed'. Returns True only if this call performed the transition."""
    updated_rows = Giving.query.filter(
        Giving.id == donation_id, Giving.status.in_(from_statuses)
    ).update({'status': new_status}, synchronize_session=False)
    db.session.commit()
    return updated_rows > 0


def _verify_with_paystack(reference):
    """Calls Paystack's own verify-transaction API and returns (ok, payload)
    where ok is True only if Paystack confirms a successful charge. Shared
    by the client-triggered verify endpoint; the webhook doesn't need this
    round trip since the webhook signature is itself the trust mechanism."""
    # Secret key read at call time (dashboard > .env), see app/paystack_client.py.
    from app import paystack_client
    return paystack_client.verify_transaction(reference)


def _notify_donation_completed(donation_id):
    """Best-effort alert to MAIL_NOTIFY_TO for a completed donation. Only
    ever called right after _set_donation_status_once() returned True for
    the 'completed' transition, so verify + webhook (or a retried webhook)
    send exactly one alert per donation. Never raises."""
    try:
        donation = db.session.get(Giving, donation_id)
        if donation is None:
            return None
        fund = GIVING_TYPE_LABELS.get(donation.giving_type,
                                      (donation.giving_type or '').replace('_', ' ').title())
        when = _accra_time(donation.created_at)
        details = [
            ('Amount', f'GH₵{Decimal(donation.amount):,.2f}'),
            ('Fund', fund or '-'),
            ('Donor', donation.donor_name or '-'),
            ('Donor email', donation.donor_email or '-'),
            ('Reference', donation.paystack_reference or '-'),
            ('Given', when.strftime('%d %b %Y, %H:%M') + ' (Accra)' if when else '-'),
            ('Confirmed', datetime.now(timezone.utc).strftime('%d %b %Y, %H:%M UTC')),
        ]
        return notify_church(
            f'New gift received: GH₵{Decimal(donation.amount):,.2f} ({fund})'[:150],
            'Online gift received', details,
            paragraphs=['A payment was confirmed by Paystack on the church website.'],
            cta_label='View giving', cta_url=external_url('admin.giving_list'),
            category='donation_completed',
        )
    except Exception as e:  # noqa: BLE001 — must never break the payment flow
        current_app.logger.error(f'donation alert failed: {type(e).__name__}')
        return None


@api_bp.route('/paystack/verify', methods=['POST'])
@limiter.limit('10 per minute;60 per hour')
def paystack_verify():
    """
    Step 2 of the client-side flow: verify the transaction server-side
    against Paystack's API before ever marking a donation completed. The
    browser's callback is never trusted on its own. This is a best-effort
    path — if the browser never calls this (closed tab, dropped network),
    /api/paystack/webhook is the authoritative fallback that reconciles it.
    """
    reference = sanitize_input((request.get_json(silent=True) or {}).get('reference', ''), single_line=True)
    if not reference:
        return jsonify({'success': False, 'message': 'Missing reference'}), 400
    # References are generated by giving_init (uuid hex). Reject anything
    # else before it is interpolated into the Paystack API URL path.
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', reference):
        return jsonify({'success': False, 'message': 'Unknown transaction'}), 404

    donation = Giving.query.filter_by(paystack_reference=reference).first()
    if not donation:
        return jsonify({'success': False, 'message': 'Unknown transaction'}), 404

    if donation.status == 'completed':
        return jsonify({'success': True, 'message': 'Already verified'}), 200

    payload, paystack_data = _verify_with_paystack(reference)
    if payload is None:
        return jsonify({'success': False, 'message': 'Payments are not configured or unreachable'}), 502

    expected_kobo = _expected_kobo(donation)
    charge_status = paystack_data.get('status')

    if payload.get('status') and charge_status == 'success' \
            and paystack_data.get('amount') == expected_kobo \
            and (paystack_data.get('currency') or '').upper() == GIVING_CURRENCY:
        if _set_donation_status_once(donation.id, 'completed', from_statuses=('pending', 'failed')):
            _notify_donation_completed(donation.id)
        return jsonify({'success': True, 'message': 'Payment verified'}), 200

    if payload.get('status') and charge_status in PAYSTACK_FINAL_FAILURE_STATUSES:
        # Definitive failure from Paystack. Only downgrade from 'pending' —
        # never stomp a 'completed' a concurrent webhook may have just set.
        _set_donation_status_once(donation.id, 'failed')
        return jsonify({'success': False, 'message': 'Payment was not successful'}), 400

    if payload.get('status') and charge_status == 'success':
        # Paid, but not the amount/currency we asked for — don't complete,
        # leave pending for manual review rather than marking failed.
        current_app.logger.warning(
            f'paystack_verify: reference={reference!r} amount/currency mismatch '
            f'(got {paystack_data.get("amount")!r} {paystack_data.get("currency")!r}, expected {expected_kobo} {GIVING_CURRENCY})'
        )
        return jsonify({'success': False, 'message': 'Payment could not be verified'}), 400

    # Still processing, or a transient Paystack/API error: leave 'pending'
    # (the webhook will reconcile it) and let the client retry later.
    return jsonify({'success': False, 'pending': True,
                    'message': 'Payment is still being confirmed. You will see it shortly.'}), 202


def _handle_giving_webhook(reference, data):
    """The original webhook body, factored out so paystack_webhook() can
    route a Giving reference here and an e-book purchase reference to
    _handle_ebook_purchase_webhook() instead."""
    donation = Giving.query.filter_by(paystack_reference=reference).first()
    if not donation:
        current_app.logger.warning(f'paystack_webhook: no donation found for reference={reference!r}')
        return jsonify({'success': True}), 200

    expected_kobo = _expected_kobo(donation)
    if data.get('status') == 'success' and data.get('amount') == expected_kobo \
            and (data.get('currency') or '').upper() == GIVING_CURRENCY:
        # A verify call may have marked it 'failed' on an earlier definitive
        # status; Paystack's signed charge.success is authoritative.
        changed = _set_donation_status_once(donation.id, 'completed', from_statuses=('pending', 'failed'))
        if changed:
            current_app.logger.info(f'paystack_webhook: donation {donation.id} marked completed')
            _notify_donation_completed(donation.id)
    else:
        current_app.logger.warning(
            f'paystack_webhook: reference={reference!r} status/amount/currency mismatch, not completing'
        )
    return jsonify({'success': True}), 200


def _handle_ebook_purchase_webhook(reference, data):
    """Same shape as _handle_giving_webhook, for an EBK-prefixed reference.
    Server-to-server fallback for when the buyer's browser never calls
    /api/ebooks/purchase/verify (closed tab, dropped network)."""
    purchase = EbookPurchase.query.filter_by(paystack_reference=reference).first()
    if not purchase:
        current_app.logger.warning(f'paystack_webhook: no ebook purchase found for reference={reference!r}')
        return jsonify({'success': True}), 200

    expected_kobo = _expected_kobo_ebook(purchase)
    if data.get('status') == 'success' and data.get('amount') == expected_kobo \
            and (data.get('currency') or '').upper() == GIVING_CURRENCY:
        changed = _set_ebook_purchase_status_once(purchase.id, 'completed', from_statuses=('pending', 'failed'))
        if changed:
            current_app.logger.info(f'paystack_webhook: ebook purchase {purchase.id} marked completed')
    else:
        current_app.logger.warning(
            f'paystack_webhook: reference={reference!r} status/amount/currency mismatch, not completing'
        )
    return jsonify({'success': True}), 200


@api_bp.route('/paystack/webhook', methods=['POST'])
@csrf.exempt
@limiter.exempt
def paystack_webhook():
    """
    Server-to-server webhook — the authoritative source of truth for
    payment status, independent of whether the payer's browser ever calls
    the client-triggered verify endpoint. Paystack requires a fast 200
    response and retries on failure/timeout, so this stays deliberately
    lightweight. Shared by both Giving donations and e-book purchases —
    routed by the reference's prefix (EBOOK_PURCHASE_REFERENCE_PREFIX,
    'EBK-', vs. Giving's plain uuid4 hex) to the right guarded-update
    helper for whichever table it belongs to.

    Trust model: there's no session/CSRF token on a server-to-server call,
    so the X-Paystack-Signature header (HMAC-SHA512 of the raw body, keyed
    with the secret key) is what proves this request actually came from
    Paystack — verified before any of the payload is trusted.
    """
    # Current secret key (dashboard > .env) at call time, so a key rotated
    # in /admin/integrations signs/validates the very next webhook.
    from app import paystack_client
    secret_key = paystack_client.secret_key()
    signature = request.headers.get('X-Paystack-Signature', '')
    raw_body = request.get_data()

    if not secret_key or not signature:
        current_app.logger.warning('paystack_webhook: missing secret key or signature header')
        return jsonify({'success': False}), 401

    expected_signature = hmac.new(secret_key.encode('utf-8'), raw_body, hashlib.sha512).hexdigest()
    if not hmac.compare_digest(expected_signature, signature):
        current_app.logger.warning('paystack_webhook: signature mismatch, rejecting')
        return jsonify({'success': False}), 401

    event = request.get_json(silent=True) or {}
    event_type = event.get('event')
    data = event.get('data', {})
    reference = data.get('reference')

    current_app.logger.info(f'paystack_webhook: received {event_type!r} for reference={reference!r}')

    if event_type != 'charge.success' or not reference:
        # Not an event this app acts on (or malformed) — 200 so Paystack
        # doesn't keep retrying something we're intentionally ignoring.
        return jsonify({'success': True}), 200

    if reference.startswith(EBOOK_PURCHASE_REFERENCE_PREFIX):
        return _handle_ebook_purchase_webhook(reference, data)
    return _handle_giving_webhook(reference, data)


# ============ E-BOOK PURCHASES / PAYSTACK ============
# Same dual verify+webhook pattern as Giving above (see CLAUDE.md), reusing
# the shared /api/paystack/webhook endpoint: an e-book purchase reference
# is prefixed 'EBK-' so the webhook (and the reference-format check) can
# tell it apart from a Giving donation's plain uuid4 hex reference.

EBOOK_PURCHASE_REFERENCE_PREFIX = 'EBK-'


def _expected_kobo_ebook(purchase):
    return int((Decimal(purchase.ebook.price_ghs) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def _set_ebook_purchase_status_once(purchase_id, new_status, from_statuses=('pending',)):
    """Same single-conditional-UPDATE pattern as _set_donation_status_once
    (see its docstring) — lets the client-triggered verify call and the
    webhook race or retry each other without ever double-processing or
    downgrading a completed purchase back to 'failed'."""
    updated_rows = EbookPurchase.query.filter(
        EbookPurchase.id == purchase_id, EbookPurchase.status.in_(from_statuses)
    ).update({'status': new_status}, synchronize_session=False)
    db.session.commit()
    return updated_rows > 0


def _ebook_download_url(purchase):
    """The buyer's unguessable Paystack reference doubles as their
    download capability token — the same pattern main.giving_thank_you
    uses to let an anonymous donor reach their receipt page, applied here
    to a download link instead of a page."""
    return url_for('main.ebook_download', ebook_id=purchase.ebook_id, reference=purchase.paystack_reference)


@api_bp.route('/ebooks/<int:ebook_id>/purchase/init', methods=['POST'])
@limiter.limit('5 per minute;20 per hour')
def ebook_purchase_init(ebook_id):
    """Step 1 of the e-book Paystack flow — mirrors /api/giving/init
    almost exactly: create a pending EbookPurchase server-side (never
    trusting a client-supplied amount) and hand back a reference for the
    browser to open the Paystack popup with."""
    try:
        from app import paystack_client
        public_key = paystack_client.public_key()
        if not (public_key and paystack_client.secret_key()):
            return jsonify({'success': False,
                            'message': 'Online payments are being set up. Please try again later.'}), 503

        ebook = Ebook.query.get(ebook_id)
        if ebook is None:
            return jsonify({'success': False, 'message': 'E-book not found'}), 404
        if ebook.is_free or not ebook.price_ghs:
            return jsonify({'success': False, 'message': 'This e-book is free to download.'}), 400
        if not ebook.file_path:
            return jsonify({'success': False, 'message': 'This e-book has no file to download yet.'}), 400

        data = request.get_json(silent=True) or {}
        email = sanitize_input(data.get('email', ''), single_line=True, max_length=255)

        from flask_login import current_user
        is_member = current_user.is_authenticated and isinstance(current_user, Member)
        if not email and is_member:
            email = current_user.email

        if not email or not validate_email(email):
            return jsonify({'success': False, 'message': 'Please enter a valid, deliverable email address'}), 400

        reference = EBOOK_PURCHASE_REFERENCE_PREFIX + uuid.uuid4().hex
        purchase = EbookPurchase(
            ebook_id=ebook.id,
            member_id=current_user.id if is_member else None,
            email=email,
            paystack_reference=reference,
            status='pending',
        )
        db.session.add(purchase)
        db.session.commit()

        return jsonify({
            'success': True,
            'reference': reference,
            'amount': float(ebook.price_ghs),
            'email': email,
            'public_key': public_key,
        }), 201

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'ebook_purchase_init error: {e}')
        return jsonify({'success': False, 'message': 'Something went wrong. Please try again.'}), 500


@api_bp.route('/ebooks/purchase/verify', methods=['POST'])
@limiter.limit('10 per minute;60 per hour')
def ebook_purchase_verify():
    """Step 2 — mirrors /api/paystack/verify: verify the transaction
    server-side against Paystack's API before ever granting access. Only a
    best-effort path; /api/paystack/webhook is the authoritative fallback."""
    reference = sanitize_input((request.get_json(silent=True) or {}).get('reference', ''), single_line=True)
    if not reference or not PAYSTACK_REFERENCE_RE.fullmatch(reference):
        return jsonify({'success': False, 'message': 'Unknown transaction'}), 404

    purchase = EbookPurchase.query.filter_by(paystack_reference=reference).first()
    if not purchase:
        return jsonify({'success': False, 'message': 'Unknown transaction'}), 404

    if purchase.status == 'completed':
        return jsonify({'success': True, 'message': 'Already verified',
                        'download_url': _ebook_download_url(purchase)}), 200

    payload, paystack_data = _verify_with_paystack(reference)
    if payload is None:
        return jsonify({'success': False, 'message': 'Payments are not configured or unreachable'}), 502

    expected_kobo = _expected_kobo_ebook(purchase)
    charge_status = paystack_data.get('status')

    if payload.get('status') and charge_status == 'success' \
            and paystack_data.get('amount') == expected_kobo \
            and (paystack_data.get('currency') or '').upper() == GIVING_CURRENCY:
        _set_ebook_purchase_status_once(purchase.id, 'completed', from_statuses=('pending', 'failed'))
        return jsonify({'success': True, 'message': 'Payment verified',
                        'download_url': _ebook_download_url(purchase)}), 200

    if payload.get('status') and charge_status in PAYSTACK_FINAL_FAILURE_STATUSES:
        _set_ebook_purchase_status_once(purchase.id, 'failed')
        return jsonify({'success': False, 'message': 'Payment was not successful'}), 400

    if payload.get('status') and charge_status == 'success':
        current_app.logger.warning(
            f'ebook_purchase_verify: reference={reference!r} amount/currency mismatch '
            f'(got {paystack_data.get("amount")!r} {paystack_data.get("currency")!r}, '
            f'expected {expected_kobo} {GIVING_CURRENCY})'
        )
        return jsonify({'success': False, 'message': 'Payment could not be verified'}), 400

    return jsonify({'success': False, 'pending': True,
                    'message': 'Payment is still being confirmed. You will see it shortly.'}), 202


def _serve_ebook_file(ebook):
    """Streams the PDF through this route rather than redirecting to its
    static/ URL, so a gated (paid) download never reveals the real,
    uuid-named storage path to the browser — only this capability URL."""
    import os
    from flask import send_from_directory, abort
    if not ebook.file_path:
        abort(404)
    directory = os.path.join(current_app.root_path, 'static', os.path.dirname(ebook.file_path))
    filename = os.path.basename(ebook.file_path)
    return send_from_directory(directory, filename, as_attachment=True,
                               download_name=secure_ebook_download_name(ebook))


def secure_ebook_download_name(ebook):
    """A readable, filesystem-safe attachment filename for the PDF."""
    safe_title = re.sub(r'[^A-Za-z0-9 _-]+', '', ebook.title or 'ebook').strip() or 'ebook'
    return f"{safe_title}.pdf"


@main_bp.route('/ebooks/<int:ebook_id>/download')
@limiter.limit('30 per minute;200 per hour')
def ebook_download(ebook_id):
    """Gated e-book download. Free books: always servable. Paid books:
    only for a logged-in Member with a completed purchase for this exact
    book, or a guest holding a completed purchase's own Paystack reference
    (unguessable uuid4 hex — the same "possession of the reference proves
    you're the payer" trust model main.giving_thank_you already uses)."""
    from flask import abort
    ebook = Ebook.query.get_or_404(ebook_id)
    if not ebook.file_path:
        abort(404)
    if ebook.is_free:
        return _serve_ebook_file(ebook)

    from flask_login import current_user
    if current_user.is_authenticated and isinstance(current_user, Member):
        purchase = EbookPurchase.query.filter_by(
            ebook_id=ebook.id, member_id=current_user.id, status='completed').first()
        if purchase:
            return _serve_ebook_file(ebook)

    reference = request.args.get('reference', '').strip()
    if reference and PAYSTACK_REFERENCE_RE.fullmatch(reference):
        purchase = EbookPurchase.query.filter_by(
            ebook_id=ebook.id, paystack_reference=reference, status='completed').first()
        if purchase:
            return _serve_ebook_file(ebook)

    abort(403)


# Member testimony submission routes register onto main_bp.
from app import testimony_submit  # noqa: E402,F401
