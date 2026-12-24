"""
SQLAlchemy models.

Column-for-column mirror of the tables created/altered in init_db.py.
init_db.py is the canonical schema bootstrap script (additive only, with
no DROP/TRUNCATE, ever). Keep this file and init_db.py in sync by hand.
"""

from datetime import datetime
from sqlalchemy import event
from app import db


# Admin dashboard sections, grouped exactly like the sidebar. Keys are what
# `@permission_required(...)` and `Admin.can(...)` take.
ADMIN_SECTION_GROUPS = [
    ('Overview', [
        ('dashboard', 'Dashboard'),
        ('giving', 'Giving'),
        ('live_stream', 'Live stream'),
    ]),
    ('People', [
        ('members', 'Members'),
        ('prayer_requests', 'Prayer requests'),
        ('messages', 'Messages'),
        ('newsletter', 'Newsletter'),
        ('sms_broadcast', 'Bulk SMS'),
        ('married_couples', 'Married couples'),
        ('volunteer_applications', 'Volunteer applications'),
    ]),
    ('Content', [
        ('video_sermons', 'Video sermons'),
        ('audio_sermons', 'Audio sermons'),
        ('devotions', 'Devotions'),
        ('ebooks', 'E-books'),
        ('testimonies', 'Testimonies'),
        ('events', 'Events'),
        ('executives', 'Executives'),
        ('ministries', 'Ministries'),
    ]),
]
ADMIN_SECTION_KEYS = [key for _, items in ADMIN_SECTION_GROUPS for key, _ in items]
ADMIN_SECTION_LABELS = {key: label for _, items in ADMIN_SECTION_GROUPS for key, label in items}
DEFAULT_NEW_ADMIN_SECTIONS = ['dashboard']

# Sections every active admin account always has, whatever its role or
# stored permission list (owner rule: all roles manage the Gallery). They
# are not grantable checkboxes; `Admin.permission_list` appends them, so
# `Admin.can('gallery')` / `@permission_required('gallery')` pass for all.
ALWAYS_GRANTED_SECTIONS = [
    ('gallery', 'Gallery'),
]
ALWAYS_GRANTED_SECTION_KEYS = [key for key, _ in ALWAYS_GRANTED_SECTIONS]
ADMIN_SECTION_LABELS.update(dict(ALWAYS_GRANTED_SECTIONS))


class Admin(db.Model):
    __tablename__ = 'admins'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True, nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='admin')  # 'admin' | 'developer' | 'pastor'
    avatar_filename = db.Column(db.String(255), nullable=True)
    reset_token = db.Column(db.String(255), nullable=True)
    reset_token_expires_at = db.Column(db.DateTime, nullable=True)
    last_login_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # JSON list of section keys (see ADMIN_SECTION_KEYS). NULL = role default:
    # developer/pastor always get everything; a legacy 'admin' row with NULL
    # keeps the full access it had before permissions existed.
    permissions = db.Column(db.Text, nullable=True)
    # Soft deactivation: admins with login logs are never hard-deleted.
    is_active_account = db.Column('is_active', db.Boolean, nullable=False, default=True)

    login_logs = db.relationship('AdminLoginLog', backref='admin', lazy='dynamic')

    @property
    def display_role(self):
        if self.role == 'developer':
            return 'Developer'
        if self.role == 'pastor':
            return 'Pastor'
        return 'Admin'

    # ---- Section permissions ----
    @property
    def has_all_sections(self):
        return self.role in ('developer', 'pastor') or self.permissions is None

    @property
    def permission_list(self):
        """Effective section keys this account may use, in sidebar order,
        plus the always-granted sections (ALWAYS_GRANTED_SECTION_KEYS)."""
        if self.has_all_sections:
            return list(ADMIN_SECTION_KEYS) + list(ALWAYS_GRANTED_SECTION_KEYS)
        import json
        try:
            stored = json.loads(self.permissions) or []
        except (TypeError, ValueError):
            stored = []
        return [k for k in ADMIN_SECTION_KEYS if k in stored] + list(ALWAYS_GRANTED_SECTION_KEYS)

    def set_permissions(self, keys):
        import json
        wanted = set(keys or [])
        self.permissions = json.dumps([k for k in ADMIN_SECTION_KEYS if k in wanted])

    def can(self, section_key):
        return section_key in self.permission_list

    # Flask-Login integration
    @property
    def is_authenticated(self):
        return True

    @property
    def is_active(self):
        # Deactivated admins can't log in (login_user refuses inactive users)
        # and are signed out by the admin decorators on their next request.
        return self.is_active_account is not False

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return f"admin:{self.id}"

    def set_password(self, raw_password):
        from werkzeug.security import generate_password_hash
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        from werkzeug.security import check_password_hash
        return check_password_hash(self.password_hash, raw_password)


class AdminLoginLog(db.Model):
    """One row per successful admin/developer login: an audit trail,
    distinct from Admin.last_login_at which only tracks the most recent."""
    __tablename__ = 'admin_login_logs'

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=False)
    login_at = db.Column(db.DateTime, default=datetime.utcnow)
    ip_address = db.Column(db.String(64), nullable=True)


class AdminAccountLog(db.Model):
    """Audit trail of account-management changes made by the developer:
    account created, role/permissions changed, activated/deactivated."""
    __tablename__ = 'admin_account_logs'

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=False)       # whose account
    changed_by_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)   # who did it
    action = db.Column(db.String(50), nullable=False)
    details = db.Column(db.Text, nullable=True)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)

    admin = db.relationship('Admin', foreign_keys=[admin_id],
                            backref=db.backref('account_logs', lazy='dynamic',
                                               order_by='AdminAccountLog.changed_at.desc()'))
    changed_by = db.relationship('Admin', foreign_keys=[changed_by_id])


class Member(db.Model):
    __tablename__ = 'members'

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(255), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False)
    phone = db.Column(db.String(50), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_active_member = db.Column('is_active', db.Boolean, nullable=False, default=True)
    avatar_filename = db.Column(db.String(255), nullable=True)
    reset_token = db.Column(db.String(255), nullable=True)
    reset_token_expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Member ID shown to people (e.g. "K7M4RXQ", app/member_codes.py). Set
    # automatically on insert (listener below), backfilled by init_db.py.
    # Nullable only so the additive ALTER works on existing rows. Never
    # editable, never reused.
    member_code = db.Column(db.String(12), unique=True, nullable=True)
    # Optional: collected at registration or added later from the profile
    # page. Used only for the birthday SMS (app/sms_notifications.py).
    date_of_birth = db.Column(db.Date, nullable=True)
    # Guards against sending the birthday SMS twice on the same day if
    # `flask sms send-birthdays` is run more than once (see
    # app/sms_notifications.py::send_birthday_sms).
    last_birthday_sms_sent_date = db.Column(db.Date, nullable=True)
    # Which ministry this member said they'd like to join at registration
    # (optional, single choice); ON DELETE SET NULL so removing a ministry
    # never fails or orphans a member row.
    ministry_id = db.Column(db.Integer, db.ForeignKey('ministries.id', ondelete='SET NULL'), nullable=True)

    donations = db.relationship('Giving', backref='member', lazy='dynamic')
    ministry_interest = db.relationship('Ministry', backref=db.backref('interested_members', lazy='dynamic'))

    @property
    def is_authenticated(self):
        return True

    @property
    def is_active(self):
        # Flask-Login's "can this account log in" flag; soft-deleted
        # members (is_active_member=False) cannot authenticate.
        return self.is_active_member

    @property
    def is_anonymous(self):
        return False

    def get_id(self):
        return f"member:{self.id}"

    def set_password(self, raw_password):
        from werkzeug.security import generate_password_hash
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        from werkzeug.security import check_password_hash
        return check_password_hash(self.password_hash, raw_password)


@event.listens_for(Member, 'before_insert')
def _assign_member_code(mapper, connection, target):
    """Every new member gets a Member ID, whichever path created it
    (pre-checked against the table; UNIQUE + commit_new_member() retry
    cover a race)."""
    if not target.member_code:
        from app.member_codes import code_in_use_sa, unique_member_code
        target.member_code = unique_member_code(code_in_use_sa(connection))


class MarriedCouple(db.Model):
    """Married couples the admin keys in by hand (owner: "we'll be giving
    you the couples at any time") so each gets an automatic wedding-
    anniversary SMS (app/sms_notifications.py, `flask sms
    send-anniversaries`, same shape as the Member birthday SMS). Not
    linked to Member, since a couple may include people who aren't website
    members at all. Single-row hard delete is fine (app/admin_married_
    couples.py): nothing else references a MarriedCouple."""
    __tablename__ = 'married_couples'

    id = db.Column(db.Integer, primary_key=True)
    husband_name = db.Column(db.String(255), nullable=False)
    husband_phone = db.Column(db.String(50), nullable=False)
    wife_name = db.Column(db.String(255), nullable=False)
    wife_phone = db.Column(db.String(50), nullable=False)
    wedding_date = db.Column(db.Date, nullable=False)
    # Guards against sending the anniversary SMS twice on the same day if
    # `flask sms send-anniversaries` is run more than once (same purpose
    # as Member.last_birthday_sms_sent_date).
    last_anniversary_sms_sent_date = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class VideoSermon(db.Model):
    __tablename__ = 'video_sermons'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    preacher = db.Column(db.String(255), nullable=False)
    youtube_url = db.Column(db.String(500), nullable=False)
    message = db.Column(db.Text, nullable=True)
    sermon_date = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class AudioSermon(db.Model):
    __tablename__ = 'audio_sermons'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    preacher = db.Column(db.String(255), nullable=False)
    audio_path = db.Column(db.String(500), nullable=False)
    message = db.Column(db.Text, nullable=True)
    sermon_date = db.Column(db.Date, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Devotion(db.Model):
    __tablename__ = 'devotions'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    quote = db.Column(db.String(500), nullable=True)
    quote_theme = db.Column(db.String(500), nullable=False)  # the "Theme" field
    writer_name = db.Column(db.String(255), nullable=False)
    reflection = db.Column(db.Text, nullable=False)
    prayer_points = db.Column(db.Text, nullable=True)  # one point per line
    declaration = db.Column(db.Text, nullable=False)
    devotion_date = db.Column(db.Date, unique=True, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class EbookCategory(db.Model):
    """Admin-managed categories for the e-book reading list (owner request:
    "let the admin add more categories"). Seeded once, additively, by
    migrate_ebook_categories.py (app/ebook_categories.py::migrate_legacy_categories)
    with 'Worship' and 'Leadership', carried over from the old fixed
    Ebook.category strings so every pre-existing row keeps resolving to a
    real category, plus 'Books', added because the owner asked for it by
    name. Admins can add more from Admin > E-books > Manage categories.
    Hard-deleted one row at a time (see app/admin_ebook_categories.py);
    deleting a category used by an ebook leaves that ebook's category_id
    NULL rather than cascading, so the book never silently disappears."""
    __tablename__ = 'ebook_categories'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.Text, nullable=True)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Ebook(db.Model):
    """Worship/Leadership/Books (and any admin-added category) reading-list
    entries. file_path is nullable: the download button only appears once
    an admin has actually uploaded a file they have the rights to
    distribute (see CLAUDE.md / no fabricated copyrighted downloads).

    `category` (the old fixed 'worship'/'leadership' string) is deprecated
    and no longer written to, kept only because CLAUDE.md forbids DROP,
    superseded by `category_id` (EbookCategory, admin-managed). is_free
    defaults True so every pre-existing row keeps behaving exactly as
    before until an admin explicitly unchecks it and sets a price.
    price_ghs mirrors Giving.amount's Numeric(10, 2) GHS-unit convention
    (never pesewas in the DB; converted to the smallest unit only at the
    Paystack API boundary, same as app/routes.py::_expected_kobo)."""
    __tablename__ = 'ebooks'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    author = db.Column(db.String(255), nullable=False)
    category = db.Column(db.String(20), nullable=True)  # deprecated; see category_id
    category_id = db.Column(db.Integer, db.ForeignKey('ebook_categories.id'), nullable=True)
    summary = db.Column(db.Text, nullable=True)
    file_path = db.Column(db.String(500), nullable=True)
    thumbnail_filename = db.Column(db.String(500), nullable=True)
    is_free = db.Column(db.Boolean, nullable=False, default=True)
    price_ghs = db.Column(db.Numeric(10, 2), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    category_ref = db.relationship('EbookCategory', backref=db.backref('ebooks', lazy='dynamic'))


class EbookPurchase(db.Model):
    """One row per Paystack-paid e-book purchase/download grant. Guest
    purchases (member_id NULL) are matched by email + the unguessable
    Paystack reference itself acting as a capability token, exactly the
    same pattern main.giving_thank_you uses to let an anonymous donor back
    onto their receipt page, just applied to a download link instead.
    status: pending|completed|failed, only ever advanced through
    app/routes.py::_set_ebook_purchase_status_once (the same single
    conditional-UPDATE pattern as _set_donation_status_once) so the
    client-triggered verify call and the webhook can't double-process each
    other. paystack_reference is prefixed 'EBK-' (see
    EBOOK_PURCHASE_REFERENCE_PREFIX in app/routes.py) so the shared
    /api/paystack/webhook can tell an e-book purchase apart from a Giving
    donation reference and route it to the right table."""
    __tablename__ = 'ebook_purchases'

    id = db.Column(db.Integer, primary_key=True)
    ebook_id = db.Column(db.Integer, db.ForeignKey('ebooks.id'), nullable=False)
    member_id = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=True)
    email = db.Column(db.String(255), nullable=False)
    paystack_reference = db.Column(db.String(255), unique=True, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending|completed|failed
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    ebook = db.relationship('Ebook', backref=db.backref('purchases', lazy='dynamic'))
    member = db.relationship('Member', backref=db.backref('ebook_purchases', lazy='dynamic'))


class Testimony(db.Model):
    __tablename__ = 'testimonies'
    __table_args__ = (db.Index('idx_testimonies_status', 'status', 'created_at'),)

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    testimony = db.Column(db.Text, nullable=False)
    image_url = db.Column(db.String(500), nullable=True)  # legacy external link; uploads use image_filename
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Uploaded photo, relative to static/ (e.g. uploads/testimonies/x.jpg).
    image_filename = db.Column(db.String(500), nullable=True)
    # Moderation: only 'approved' rows are public. Defaults to approved so
    # admin-added and pre-existing rows stay visible; member submissions
    # are created as 'pending'.
    status = db.Column(db.String(20), nullable=False, default='approved', server_default='approved')
    member_id = db.Column(db.Integer, nullable=True)  # submitting member, if any
    submitted_at = db.Column(db.DateTime, nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by_admin_id = db.Column(db.Integer, nullable=True)

    @property
    def initials(self):
        """One or two letters for the no-photo monogram avatar."""
        parts = [p for p in (self.name or '').split() if p[:1].isalpha()]
        if not parts:
            return '?'
        if len(parts) == 1:
            return parts[0][0].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class Event(db.Model):
    """Church events shown on the public /events page. Only is_published
    rows are public; past/upcoming split is by start_at vs. now.

    The table predates this model: `event_date` and `image_url` are the
    original columns, kept (never dropped). `start_at` is the real date
    field: init_db.py backfills it from event_date, and the app writes
    event_date = start_at on every save because the legacy column is
    NOT NULL. A row whose start_at is still NULL is hidden everywhere."""
    __tablename__ = 'events'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    start_at = db.Column(db.DateTime, nullable=True)   # NULL only on un-backfilled legacy rows; the form requires it
    end_at = db.Column(db.DateTime, nullable=True)
    location = db.Column(db.String(255), nullable=True)
    image_filename = db.Column(db.String(500), nullable=True)  # relative to static/, e.g. uploads/events/x.jpg
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Legacy columns (original schema), optional in the model.
    event_date = db.Column(db.DateTime, nullable=True)
    image_url = db.Column(db.String(500), nullable=True)

    @property
    def image_src(self):
        """URL to render for the event image, or None: an uploaded file
        (image_filename, under static/) wins; otherwise a legacy external
        http(s) image_url is used as-is."""
        if self.image_filename:
            from flask import url_for
            return url_for('static', filename=self.image_filename)
        if self.image_url and self.image_url.startswith(('http://', 'https://')):
            return self.image_url
        return None


class ChurchExecutive(db.Model):
    """Church executives shown on the About page (picture, full name,
    role/position only), separate from the hand-written board/leadership
    block. Only is_published rows are public, ordered by display_order
    then id. photo_filename is relative to static/, e.g.
    uploads/executives/<uuid>.jpg; NULL shows an initials monogram."""
    __tablename__ = 'church_executives'

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(255), nullable=False)
    role_title = db.Column(db.String(255), nullable=False)
    photo_filename = db.Column(db.String(500), nullable=True)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def initials(self):
        """One or two letters for the no-photo monogram."""
        parts = [p for p in (self.full_name or '').split() if p[:1].isalpha()]
        if not parts:
            return '?'
        if len(parts) == 1:
            return parts[0][0].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class LeadershipMember(db.Model):
    """Hand-curated "Our leadership team" board on the About page, shown in
    alternating left/right cards. Separate from ChurchExecutive (photo +
    name + role only): this carries a full profile (role pill, title,
    short tags, rich bio, optional scripture, optional contact email) and
    is restricted to developer + pastor only (see app/admin_leadership.py's
    LEADERSHIP_ROLES; never a grantable 'admin' section).
    photo_filename is relative to static/, e.g. uploads/leadership/<uuid>.jpg;
    NULL shows an initials monogram, same as ChurchExecutive. tags is one
    short tag per line. bio / scripture_text use the same lightweight
    **bold** markup as Ministry.detail_content
    (app/ministries.py::render_detail_content)."""
    __tablename__ = 'leadership_members'

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(255), nullable=False)
    role_pill = db.Column(db.String(255), nullable=False)
    title = db.Column(db.String(255), nullable=False)
    tags = db.Column(db.Text, nullable=True)
    bio = db.Column(db.Text, nullable=False)
    scripture_text = db.Column(db.Text, nullable=True)
    scripture_citation = db.Column(db.String(255), nullable=True)
    contact_email = db.Column(db.String(255), nullable=True)
    photo_filename = db.Column(db.String(500), nullable=True)
    display_order = db.Column(db.Integer, nullable=False, default=0)
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @property
    def tag_list(self):
        return [t.strip() for t in (self.tags or '').split('\n') if t.strip()]

    @property
    def initials(self):
        """One or two letters for the no-photo monogram."""
        parts = [p for p in (self.full_name or '').split() if p[:1].isalpha()]
        if not parts:
            return '?'
        if len(parts) == 1:
            return parts[0][0].upper()
        return (parts[0][0] + parts[-1][0]).upper()


class Ministry(db.Model):
    """Church ministries shown on the public /ministries page (admin CRUD
    under the 'ministries' permission, app/admin_ministries.py). Each
    published ministry also gets a "know more" detail page at
    /ministries/<slug>. Only is_published rows are public, ordered by
    display_order then id. slug is unique and URL-safe, auto-generated
    from name when left blank (app/ministries.py::unique_slug). Hard
    deleted one row at a time: VolunteerApplication.ministry_id is the one
    foreign key pointing at a Ministry, and it's ON DELETE SET NULL, so
    deleting a ministry never fails or orphans an admin-visible row; soft
    delete still isn't needed here."""
    __tablename__ = 'ministries'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    slug = db.Column(db.String(255), unique=True, nullable=False)
    short_description = db.Column(db.Text, nullable=False)
    detail_content = db.Column(db.Text, nullable=True)
    # Relative to static/, e.g. uploads/ministries/<uuid>_<name>.jpg.
    image_filename = db.Column(db.String(500), nullable=True)
    icon = db.Column(db.String(100), nullable=True)  # Font Awesome class, e.g. "fa-children"
    display_order = db.Column(db.Integer, nullable=False, default=0)
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


VOLUNTEER_APPLICATION_STATUSES = ('new', 'contacted', 'archived')


class VolunteerApplication(db.Model):
    """Public /volunteer form submissions ("I'd like to serve" signups),
    optionally tied to one Ministry the applicant picked from the
    published list (app/ministries.py::get_published_ministries()).
    ministry_id is NULL for the "Other / not sure yet" option, never a
    sentinel row. Admin triage lives under the 'volunteer_applications'
    permission (app/admin_volunteers.py): status moves new -> contacted ->
    archived (or back), never a full edit of the applicant's own data.
    Hard deleted one row at a time: nothing references a
    VolunteerApplication by foreign key."""
    __tablename__ = 'volunteer_applications'

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(255), nullable=False)
    email = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    ministry_id = db.Column(db.Integer, db.ForeignKey('ministries.id', ondelete='SET NULL'), nullable=True)
    availability_note = db.Column(db.Text, nullable=True)
    message = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='new')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    ministry = db.relationship('Ministry')


class LiveStreamSetting(db.Model):
    __tablename__ = 'live_stream_settings'

    id = db.Column(db.Integer, primary_key=True)
    is_live = db.Column(db.Boolean, nullable=False, default=False)
    # Which platform the current/next broadcast is on. The matching URL
    # column (youtube_url / facebook_url) is read for the embed; the other
    # is left as-is so switching platforms doesn't lose the saved link.
    platform = db.Column(db.String(20), nullable=False, default='youtube')
    youtube_url = db.Column(db.String(500), nullable=True)
    facebook_url = db.Column(db.String(500), nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class SiteSetting(db.Model):
    """Editable site information (phone, email, service times, socials...),
    one row per key, value JSON-encoded. Missing keys fall back to
    app/site_settings.py::DEFAULTS. Edited by developer/pastor only."""
    __tablename__ = 'site_settings'

    setting_key = db.Column(db.String(64), primary_key=True)
    setting_value = db.Column(db.Text, nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_by_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)


class SiteSettingsLog(db.Model):
    """Audit trail of site-settings saves: who, when, which fields."""
    __tablename__ = 'site_settings_logs'

    id = db.Column(db.Integer, primary_key=True)
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    changed_fields = db.Column(db.Text, nullable=True)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)

    admin = db.relationship('Admin')


class IntegrationSetting(db.Model):
    """Developer-editable integration credentials (Resend API key, mail
    addresses...). Every value is Fernet-encrypted, read via
    app/integrations.py::get_integration(), never directly."""
    __tablename__ = 'integration_settings'

    id = db.Column(db.Integer, primary_key=True)
    setting_key = db.Column(db.String(64), unique=True, nullable=False)
    value_encrypted = db.Column(db.Text, nullable=True)
    is_secret = db.Column(db.Boolean, nullable=False, default=False)
    updated_by_admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow)


class IntegrationSettingLog(db.Model):
    """Audit trail of integration-setting changes: key name, action, who,
    when. Never the value."""
    __tablename__ = 'integration_setting_logs'

    id = db.Column(db.Integer, primary_key=True)
    setting_key = db.Column(db.String(64), nullable=False)
    action = db.Column(db.String(20), nullable=False)   # saved | removed | test_sent | test_ok | test_failed
    admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    changed_at = db.Column(db.DateTime, default=datetime.utcnow)

    admin = db.relationship('Admin')


class PrayerRequest(db.Model):
    __tablename__ = 'prayer_requests'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    email = db.Column(db.String(255), nullable=False)
    topic = db.Column(db.String(255), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Admin triage: "prayed for / followed up" marker. Previously this
    # inbox had no workflow state at all, so rows just accumulated forever.
    is_handled = db.Column(db.Boolean, nullable=False, default=False)


class ContactMessage(db.Model):
    __tablename__ = 'contact_messages'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    email = db.Column(db.String(255), nullable=False)
    phone = db.Column(db.String(20), nullable=True)
    subject = db.Column(db.String(255), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    # Same admin triage marker as PrayerRequest.is_handled.
    is_handled = db.Column(db.Boolean, nullable=False, default=False)


class NewsletterSubscriber(db.Model):
    __tablename__ = 'newsletter_subscribers'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    subscribed_at = db.Column(db.DateTime, default=datetime.utcnow)


class NewsletterCampaign(db.Model):
    """A newsletter written in the admin and sent as a Resend Broadcast
    (app/admin_newsletter.py). status: draft | sending | sent | failed,
    only ever advanced with a conditional UPDATE so a double-click can't
    send twice."""
    __tablename__ = 'newsletter_campaigns'

    id = db.Column(db.Integer, primary_key=True)
    subject = db.Column(db.String(150), nullable=False)
    preview_text = db.Column(db.String(150), nullable=True)
    body_text = db.Column(db.Text, nullable=False)
    cta_label = db.Column(db.String(40), nullable=True)
    cta_url = db.Column(db.String(500), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='draft')
    mailchimp_campaign_id = db.Column(db.String(64), nullable=True)  # legacy, unused (now Resend)
    author_admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    recipient_count = db.Column(db.Integer, nullable=True)
    error = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    sent_at = db.Column(db.DateTime, nullable=True)
    provider = db.Column(db.String(20), nullable=True)               # 'resend'
    provider_message_id = db.Column(db.String(64), nullable=True)    # Resend broadcast id
    sending_started_at = db.Column(db.DateTime, nullable=True)       # for the stuck-send reset
    # Optional PDF attached by the admin (app/admin_newsletter.py). Resend's
    # Broadcasts API has no attachments parameter (unlike POST /emails), so
    # the file is never emailed as an attachment: it's stored under
    # app/static/uploads/newsletter/ (same convention as Ebook.file_path)
    # and the rendered email links to it instead.
    pdf_attachment_path = db.Column(db.String(500), nullable=True)

    author = db.relationship('Admin')


class Giving(db.Model):
    __tablename__ = 'giving'

    id = db.Column(db.Integer, primary_key=True)
    amount = db.Column(db.Numeric(10, 2), nullable=False)
    giving_type = db.Column(db.String(100), nullable=False)
    donor_name = db.Column(db.String(255), nullable=False)
    donor_email = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    paystack_reference = db.Column(db.String(255), unique=True, nullable=True)
    status = db.Column(db.String(20), nullable=False, default='pending')  # pending|completed|failed
    member_id = db.Column(db.Integer, db.ForeignKey('members.id'), nullable=True)


class GalleryPhoto(db.Model):
    """Public /gallery photos (admin: 'gallery' section, always granted).
    image_filename is relative to static/, e.g. uploads/gallery/photos/x.jpg.
    Hard-deleted one row at a time (nothing references it), file removed too."""
    __tablename__ = 'gallery_photos'

    id = db.Column(db.Integer, primary_key=True)
    image_filename = db.Column(db.String(500), nullable=False)
    caption = db.Column(db.String(255), nullable=True)
    album = db.Column(db.String(100), nullable=True)          # e.g. "Sunday service", "Youth"
    taken_on = db.Column(db.Date, nullable=True)
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    uploaded_by_admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    uploaded_by = db.relationship('Admin')

    @property
    def image_src(self):
        from flask import url_for
        return url_for('static', filename=self.image_filename)


class GalleryVideo(db.Model):
    """Public /gallery videos: a YouTube link (source='youtube') or an
    uploaded MP4/WebM (source='upload', files under static/uploads/gallery/
    videos/). Same single-row delete rule as GalleryPhoto."""
    __tablename__ = 'gallery_videos'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text, nullable=True)
    source = db.Column(db.String(10), nullable=False, default='youtube')  # 'youtube' | 'upload'
    youtube_url = db.Column(db.String(500), nullable=True)
    video_filename = db.Column(db.String(500), nullable=True)
    poster_filename = db.Column(db.String(500), nullable=True)
    taken_on = db.Column(db.Date, nullable=True)
    is_published = db.Column(db.Boolean, nullable=False, default=True)
    uploaded_by_admin_id = db.Column(db.Integer, db.ForeignKey('admins.id'), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    uploaded_by = db.relationship('Admin')


# Secondary indexes for list/dashboard sorting and filtering, created
# additively by init_db.py (PERFORMANCE_INDEXES); keep names in sync.
db.Index('ix_giving_status_created_at', Giving.status, Giving.created_at)
db.Index('ix_members_created_at', Member.created_at)
db.Index('ix_contact_messages_created_at', ContactMessage.created_at)
db.Index('ix_prayer_requests_created_at', PrayerRequest.created_at)
db.Index('ix_newsletter_subscribers_subscribed_at', NewsletterSubscriber.subscribed_at)
db.Index('ix_admin_login_logs_login_at', AdminLoginLog.login_at)
db.Index('ix_video_sermons_sermon_date', VideoSermon.sermon_date)
db.Index('ix_audio_sermons_sermon_date', AudioSermon.sermon_date)
db.Index('ix_ministries_public', Ministry.is_published, Ministry.display_order)
db.Index('ix_volunteer_applications_created_at', VolunteerApplication.created_at)
db.Index('ix_volunteer_applications_status', VolunteerApplication.status)
