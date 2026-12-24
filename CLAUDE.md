# Triumphant Assemblies of God: Church Management System

Public church website + admin dashboard for Triumphant Assemblies of God
Ghana (Accra, Gbebu Rd).

## Tech stack (authoritative, not Django)

The original product spec was written with Django-flavored language. This
repo is, and stays, **Flask**:

- **Backend**: Flask 2.3, application-factory pattern (`app/__init__.py`).
- **ORM**: Flask-SQLAlchemy (`app/models.py`). MySQL via PyMySQL (installed
  as a drop-in `MySQLdb` replacement).
- **Auth**: Flask-Login (two model classes, one login manager, see below),
  Flask-WTF for CSRF + forms, `werkzeug.security` for password hashing.
- **Frontend**: Jinja2 templates, Bootstrap 5, vanilla JS, Chart.js (admin
  dashboard, via CDN). Gold (`#C8973A`) / royal blue (`#0D2B6B`) theme;
  see `app/static/css/style.css` custom properties.
- **Payments**: Paystack, called directly via `requests` (no SDK).
- **Schema bootstrap**: `init_db.py` (raw `MySQLdb`, additive only). Not
  Alembic/Flask-Migrate, deliberately skipped, see below.

If you're asked to implement something from the original spec and it says
"Django," translate it into the Flask equivalent instead of introducing a
second framework.

## Non-negotiable: dependency tracking

**Any package installed (via `pip install`, etc.) must be added to
`requirements.txt` in the same change, never leave an install untracked.**
`requirements.txt` is the single source of truth for what this project
needs; a dependency that works locally but is missing from it will fail
the moment someone else (or a fresh deploy) runs `pip install -r
requirements.txt`. Pin the version actually installed, and note what it's
for with a short comment if it's not obvious from context.

## Non-negotiable: data safety

**No code may ever `DROP` or `TRUNCATE` a table**, in `init_db.py`, in a
migration, in an admin route, anywhere. All deletes operate on a single
record. Prefer soft delete (see `Member.is_active_member`) where the row
might be referenced elsewhere (e.g. a member with donation history);
hard-delete single rows only when nothing else references them (e.g.
`VideoSermon`, `AudioSermon`). Bulk pruning (e.g. the devotion 60-record
cap) must be a single bounded `DELETE ... WHERE id IN (...)` targeting only
the specific excess rows, never a loop of admin-triggered deletes framed
as "clean up everything," never `TRUNCATE`.

This is enforced by a Claude Code hook in `.claude/settings.json` that
blocks Bash commands and Edit/Write file changes containing
`DROP TABLE` / `DROP DATABASE` / `TRUNCATE`. If the hook fires and you
believe it's a false positive, stop and ask rather than working around it.

## Schema bootstrap: `init_db.py` is canonical

`init_db.py` is a standalone script (not part of the Flask app) that
`CREATE DATABASE IF NOT EXISTS`s and then additively creates/alters tables.
`app/models.py` is a hand-maintained SQLAlchemy mirror of the same tables;
**keep the two in sync by hand** when you add a column or table. There is
no `db.create_all()` anywhere in the app lifecycle and no Alembic/
Flask-Migrate; this is a single-developer project and additive raw SQL is
simpler to audit against the no-DROP rule than a migrations framework. Run
`python init_db.py` after changing either file (it's idempotent).

## Auth architecture

Two separate model classes, `Admin` and `Member` (`app/models.py`), share
one `flask_login.LoginManager`. Each model's `get_id()` returns a
compound id (`"admin:<id>"` / `"member:<id>"`); the shared `user_loader` in
`app/__init__.py` dispatches on the prefix. This exists because Admin and
Member are structurally different (separate login pages, separate
password-reset flows, near-zero field overlap): don't collapse them into
a single `User(role)` table.

`Admin.role` is one of `'admin' | 'developer' | 'pastor'` (plain
`VARCHAR(20)`, no DB-level enum), shown as a colored badge (gold/admin,
blue/developer, green/pastor).

**Per-section permissions.** The admin dashboard is split into section
keys, grouped like the sidebar (`ADMIN_SECTION_GROUPS` in `app/models.py`):
Overview: `dashboard`, `giving`, `live_stream`; People: `members`,
`prayer_requests`, `messages`, `newsletter`; Content: `video_sermons`,
`audio_sermons`, `devotions`, `ebooks`, `testimonies`, `events`.
- Developer and Pastor always have every section (`Admin.permissions` is
  ignored/NULL for them). Pastor = full content access, but no account
  management.
- Role `admin` gets exactly the sections in `admins.permissions` (TEXT,
  JSON list of keys). New admins default to `['dashboard']`. **NULL means
  "role default"**: a legacy `admin` row with NULL keeps full access to all
  sections (what it had before permissions existed) until the developer
  saves its access once.
- **Always-granted sections** (`ALWAYS_GRANTED_SECTIONS` in
  `app/models.py`, currently just `gallery`) sit outside the grantable
  grid: `Admin.permission_list` appends them for **every** admin account,
  whatever its role or stored list, so `can('gallery')` and
  `@permission_required('gallery')` pass for admin, developer and pastor
  alike (owner rule: all roles manage the Gallery). They are never
  rendered as checkboxes, and `set_permissions()` cannot remove them.
- `Admin.can(key)` / `Admin.permission_list` are the single source of
  truth; templates use `current_user.can('members')`.
- Enforcement is server-side: every section route uses
  `@permission_required('<key>')` (`app/decorators.py`): a denied admin
  is flashed and redirected to the dashboard (JSON `/admin/api/*` → 403).
  `/admin/dashboard` itself stays open to any active admin (it's the
  landing page); without `dashboard` it shows only links to their
  sections. With `dashboard`, each figure/chart/list is limited to sections
  the admin has; `/admin/api/chart-data` and `/admin/api/recent-activity`
  filter the same way and are cached per permission set
  (`_permission_cache_key`), so admins never share a cached payload.
  The sidebar hides links the account can't use. Any new admin route must
  get a `@permission_required(...)` (or `@developer_required`).

**Account management** (`app/admin_manage.py` routes on `admin_bp`,
`@developer_required`): `/admin/accounts` lists accounts; Add admin
(name, email, role, temporary password via the in-page generator, active
toggle, section checkboxes); the account edit page has an Access panel
(role, active, sections) and an Access history table. Accounts are never
deleted; `admins.is_active` (`Admin.is_active_account`) soft-deactivates
them: `login_user()` refuses them and the admin decorators sign out a
deactivated admin on their next request. Lockout guard: a developer can't
demote or deactivate themselves, and at least one active developer must
always remain. Every create/role/sections/activation change is written to
`admin_account_logs` (`AdminAccountLog`: whose account, who changed it,
action, details, when). The three original accounts are still seeded once
by `init_db.py` from `.env` (`ADMIN_DEFAULT_*` / `DEVELOPER_DEFAULT_*` /
`PASTOR_DEFAULT_*`), each with a hardcoded fallback default.

- `app/decorators.py`: `@admin_required` / `@member_required`, layered on
  top of Flask-Login's session handling, so a logged-in Member can't hit
  `/admin/*` and vice versa. `@permission_required(section_key)` adds the
  per-section check above. `@developer_required` is stricter still:
  only `role == 'developer'` passes, used for account management and the
  login-audit log.
- Admin sessions get a shorter idle timeout (`ADMIN_SESSION_LIFETIME` in
  `config.py`, enforced in `app/__init__.py`'s `before_request` hook) than
  the general 7-day member session.
- **Admin URL is obscurity-hardened, not just permission-gated.** The admin
  blueprint's URL prefix comes from `config.py`'s `ADMIN_URL_PREFIX`
  (default a non-dictionary-word `/portal-9f3ac7d1`, overridable via the
  `ADMIN_URL_PREFIX` env var; `TestingConfig` pins it to `/admin` so the
  test suite's hardcoded paths keep working). `app/__init__.py` reads it
  for blueprint registration, the admin-session-timeout check, the
  JSON-vs-redirect `_wants_json()` helper, and the 413 gallery-upload
  handler; `app/decorators.py::permission_required` reads it for its
  JSON-vs-redirect branch; `app/routes.py`'s `robots.txt` route reads it
  for the `Disallow` line. `app/admin.py`'s `Blueprint('admin', ...)` is
  deliberately registered with **no** `url_prefix` of its own; it's always
  supplied at `register_blueprint()` time from this config value. Any new
  code that needs the admin path prefix must read
  `current_app.config['ADMIN_URL_PREFIX']`, never hardcode `/admin`. This
  sits on top of, not instead of, the existing `noindex`/`robots.txt`/
  rate-limiting defenses above: real access control is still
  `@admin_required`/`@permission_required`, the URL is just not
  guessable.
- Password reset (`app/admin.py`, `app/auth.py`): `itsdangerous`
  time-limited, single-use tokens (30 min, `RESET_TOKEN_MAX_AGE`) +
  `app/email_utils.py::send_password_reset()` (branded HTML + text,
  `app/templates/email/transactional.html`, links built from `SITE_URL`).
  The response is always the same generic flash: never branch on
  whether the email sent.
- Transactional email (`app/email_utils.py::send_email()`): provider
  chosen per send: `RESEND_API_KEY` set → Resend (via
  `app/resend_client.py`, the single shared Resend HTTP client: plain
  `requests`, Idempotency-Key, one retry on 429/5xx, `ResendError`);
  else `SMTP_HOST` → smtplib; else not sent (recipient/subject logged;
  body printed to console only in debug, never in testing/production,
  never flashed). `MAIL_FROM` must be on a Resend-verified domain;
  `MAIL_REPLY_TO` optional; `MAIL_NOTIFY_TO` (optional) gets an alert for
  each contact message / prayer request / new website member registration
  (`app/auth.py::_notify_new_member`: name, member ID if set, email, phone,
  link to the admin member profile) / completed donation
  (`app/routes.py::_notify_donation_completed`, called only when
  `_set_donation_status_once(..., 'completed')` returned True, so verify +
  webhook send exactly one alert) (`notify_church()`: rendered in
  the request, sent from a daemon thread, one attempt, 5s timeout, never
  raises or delays the form). Prayer alerts carry no name/contact/topic/
  text, only a timestamp + link to `/admin/prayer-requests`.
  Keys are read at call time via `app/integrations.py::get_integration`
  (admin-saved > config/env).
- Integrations (`/admin/integrations`, `app/admin_integrations.py`,
  **`@developer_required`**): grouped sections, each with a status badge.
  Payments: `PAYSTACK_SECRET_KEY` (`sk_test_`/`sk_live_`, secret) +
  `PAYSTACK_PUBLIC_KEY` (`pk_test_`/`pk_live_`), Test/Live mode badge from
  the prefix, mismatch warning, "Test connection" (GET `/bank?currency=GHS`
  via `app/paystack_client.py`). Email: `RESEND_API_KEY`,
  `RESEND_AUDIENCE_ID`, `MAIL_FROM`, `MAIL_REPLY_TO`, `MAIL_NOTIFY_TO`.
  Registration: `VYNFY_API_KEY` (secret) + `VYNFY_BASE_URL` (optional
  https override; default `https://sms.vynfy.com`), used by
  `app/vynfy_client.py`. Vynfy (vynfy.com) is a Ghanaian SMS/OTP provider,
  so "registration integration" = OTP phone verification of a new member.
  Only the paths Vynfy publishes are coded, as named constants
  (`X-API-Key` header, `POST /api/v1/send`, `POST /otp/v1/generate`);
  the OTP **verify** path is unpublished, so `OTP_VERIFY_PATH` is None and
  `verify_registration()` raises `VynfyError` rather than guess an
  endpoint. Nothing is wired into `auth.register` yet (registration fields
  pending) and `is_enabled()` is False until a key is saved, so an
  unconfigured install never makes a Vynfy call. The full API reference is
  behind a Vynfy login: see the module docstring's OWNER TODO. Stored in `integration_settings`, every value
  Fernet-encrypted (key = `INTEGRATIONS_ENCRYPTION_KEY`, else HKDF-SHA256
  of `SECRET_KEY`); rotating either makes saved values undecryptable →
  treated as unset (falls back to .env) and shown as "Needs re-entering".
  Any module needing one of these keys must read it with
  `get_integration(key, default)`, never `current_app.config`/`os.environ`
  directly, never the table. It never raises (missing table → env, logged
  once); only ciphertext is cached (Flask-Caching, 60s, invalidated on
  save). Secrets are masked (`re_••••1234`, `sk_test_••••1234`), never rendered/logged/flashed;
  page is `Cache-Control: no-store`; POSTs are CSRF'd + rate-limited;
  changes (key name/action/who/when, never values) audit to
  `integration_setting_logs`. Tests: `tests/test_integrations.py`,
  `tests/test_integrations_paystack.py`.

## Blueprints

- `main_bp` / `api_bp` (`app/routes.py`): public site + JSON API.
- `admin_bp` (`app/admin.py`, `/admin` prefix): dashboard, member mgmt,
  sermons, devotions, live-stream toggle, giving overview. Account
  management (add/access/activate), testimonies and events routes live in
  `app/admin_manage.py`, registered on the same `admin_bp` (imported at the
  bottom of `app/admin.py`).
- `auth_bp` (`app/auth.py`, `/members` prefix): member register/login/
  logout/profile/password-reset.

## Feature checklist (spec → implementation)

- [x] Admin login (dedicated page, session timeout, forgot password)
- [x] Member registration/login/profile/password-reset on the public site
- [x] "Go Live" toggle (`LiveStreamSetting`, singleton row, `admin_bp`):
      public live-stream section on the homepage only renders when live
- [x] Member management (admin CRUD, soft delete, profile + donation
      history view)
- [x] Video sermon management (YouTube URL, title, preacher, date,
      message, delete)
- [x] Audio sermon management (upload, delete, single-track playback via
      `main.js`)
- [x] Dashboard stats (`admin/dashboard.html` + `/admin/api/chart-data`):
      total members, total donations, donation trend + member growth
      charts, recent registrations/donations
- [x] Daily devotion management: one per day (app-level pre-check + DB
      `UNIQUE` constraint on `devotion_date`), auto-set date, latest-60
      pruning (`app/admin.py::devotion_add`). The pre-check is TOCTOU-racy
      by nature (two admins could both pass it before either commits);
      the DB `UNIQUE` constraint is the real guardrail; the commit is
      wrapped in `try/except IntegrityError` so a genuine race ends in a
      clean flash message, not a 500.
- [x] Paystack giving: `Giving` extended in place (`paystack_reference`
      has a DB `UNIQUE` constraint, `status`, `member_id`).
      Keys: every Paystack use (`/giving` page `data-paystack-key`,
      `/api/giving/init`, verify, webhook HMAC) reads them at call time
      through `app/paystack_client.py` (`get_integration`, dashboard >
      .env), so a key saved in Admin > Integrations applies on the next
      request. Without both keys `/giving` shows "Online giving is being
      set up" and `/api/giving/init` returns 503.
      `/api/giving/init` creates the pending row. Two independent paths
      can mark it `completed`, and both go through
      `app/routes.py::_set_donation_status_once` (a single conditional
      `UPDATE ... WHERE status IN (...)`, never a Python read-then-write)
      so they can't double-process or race each other:
      - `/api/paystack/verify`: client-triggered after the Inline JS
        popup closes; calls Paystack's verify-transaction API before
        trusting anything. Best-effort: the browser might never call it.
      - `/api/paystack/webhook`: server-to-server, authoritative
        fallback for when the browser doesn't call verify (closed tab,
        dropped network). Trusts the payload only after checking the
        `X-Paystack-Signature` header (HMAC-SHA512 over the raw body with
        the current `PAYSTACK_SECRET_KEY`, read via `get_integration` on
        every call); exempted from CSRF (no session on a
        server-to-server call, the signature is the auth) and from
        rate-limiting (exempted via `@limiter.exempt`, since it's Paystack
        calling in, not a public user). To use this in production, add
        `https://<your-domain>/api/paystack/webhook` as the webhook URL
        in the Paystack dashboard (the URL is also shown on Admin >
        Integrations). Use the same mode (test/live) for the webhook as
        for the saved secret key.
- [x] Contact page map (keyless Google Maps embed, real address, no
      invented coordinates) + "Get Directions" via `navigator.geolocation`
- [x] Newsletter via Resend Broadcasts (`app/admin_newsletter.py` routes
      on `admin_bp`; `app/newsletter_resend.py` = contacts/broadcasts calls
      over the shared `app/resend_client.py`; `app/newsletter_render.py` +
      `templates/email/newsletter.html`). Admin writes plain text (escaped,
      then blank line = paragraph, "- " = bullet, bare http(s) URLs
      linked, `**bold**`); rendered into the branded email with live
      preview, saved as a `newsletter_campaigns` draft, test-sent to the
      writer (POST /emails), then sent after a confirm page. Send first
      syncs `newsletter_subscribers` into the segment without ever
      re-subscribing opted-out contacts (existing contacts are only added
      to the segment, never re-created), then creates + sends the
      broadcast (unsubscribe link = `{{{RESEND_UNSUBSCRIBE_URL}}}`, passed
      into the template as a value). Reply-to = the sending admin's email.
      Double-send guard: conditional `UPDATE ... WHERE status IN
      ('draft','failed')` → `sending` (pattern of
      `_set_donation_status_once`) + Idempotency-Key on the send; a send
      stuck >15 min can be reset ("Mark as not sent") after checking the
      broadcast status. Settings: `RESEND_API_KEY` (Full access),
      `RESEND_AUDIENCE_ID`, `MAIL_FROM` (Integrations page or env),
      `SITE_URL` (env); without them drafting/preview still works,
      sending is disabled. `mailchimp_campaign_id` column is a legacy
      leftover, unused.
- [x] CSRF on every POST route/form; parameterized queries via the ORM
- [x] Site settings (`/admin/site-settings`, `app/admin_site_settings.py`
      + `app/site_settings.py`): phone(s), WhatsApp, email, address,
      digital address, maps search text, service times (structured rows),
      office hours, social links (per-platform host check), giving
      bank/MoMo note, footer about, tagline, founded year, leader emails.
      **Only role developer** (`@roles_required`, `SETTINGS_ROLES` in
      `app/admin_site_settings.py`), not pastor, never a grantable section
      for 'admin'. Key/value table `site_settings` +
      audit table `site_settings_logs`. Templates read `church_info`
      (context processor, cached via Flask-Caching, cleared on save;
      `site_settings` is an alias). Missing keys / DB errors fall back to
      `site_settings.DEFAULTS`. **Don't hardcode phone/email/times/social
      URLs in templates; add a setting instead.** Routes no longer pass
      `CHURCH_INFO` (legacy dict in `routes.py`, unused).
- [x] Gallery (`app/admin_gallery.py` on `admin_bp`, public
      `main.gallery` in `app/routes.py`): tables `gallery_photos` /
      `gallery_videos`. Section key `gallery` is **always granted to every
      admin account** (`ALWAYS_GRANTED_SECTIONS`, see Per-section
      permissions); all three roles add and delete, still enforced by
      `@permission_required('gallery')`. Admin `/admin/gallery/photos`
      (multi-file upload, up to 20 at a time, magic-byte JPEG/PNG/WebP,
      8 MB each, caption/album/date per batch, edit, single-row delete
      that also removes the file) and `/admin/gallery/videos` (YouTube
      link validated with `is_youtube_url` + `youtube_embed_url`, or an
      MP4/WebM upload ≤15 MB inside the 16 MB `MAX_CONTENT_LENGTH` (not
      raised; longer videos go on YouTube), optional poster, background
      compression via `media.schedule_compression`). Images go through
      `media.process_uploaded_image`. A 413 under `/admin/gallery/` is
      flashed back to the page instead of the JSON error. Public
      `/gallery` shows only `is_published` rows: album filter chips,
      uniform 4:3 grid, accessible lightbox (`static/js/gallery.js`:
      focus trap, Esc, arrows, caption/alt), click-to-load YouTube facade
      (thumbnails from `i.ytimg.com`, allowed by the `img-src https:`
      CSP) or `<video controls preload="none" poster>`, empty states,
      paging per section; listed in `sitemap.xml`. Tests:
      `tests/test_gallery.py`.
- [x] "Our leadership team" board on the About page (`app/admin_leadership.py`
      on `admin_bp`, model `LeadershipMember`, helpers in
      `app/leadership.py`): full profiles (role pill, title, tags, rich bio,
      optional scripture quote + citation, optional contact email, photo)
      with up/down reordering and publish toggle, same CRUD shape as
      `app/admin_executives.py` but **restricted to developer + pastor only**
      (`LEADERSHIP_ROLES` in `app/admin_leadership.py`, via
      `@roles_required`; never a grantable 'admin' section, same pattern as
      Site settings). This replaced a fully hand-written HTML block in
      `about.html` (4 real leaders hardcoded with inline `<b>`/`<em>` markup
      and reading their contact emails from Site settings'
      `leader_emails.<key>` values); those `leader_email_*` Site settings
      fields are now unused leftovers (kept, not removed, same as
      `CHURCH_INFO`/`mailchimp_campaign_id`), superseded by each leader's own
      `contact_email`. `about.html`'s leadership section is hidden entirely
      until at least one row is published, same as Executives. `bio` /
      `scripture_text` use the same lightweight **bold**-only markup as
      `Ministry.detail_content` (`app/ministries.py::render_detail_content`):
      no raw HTML is ever stored, so italics from the old hand-written
      version were dropped when the original 4 leaders were migrated into
      the table. Photos are stored under `static/uploads/leadership/`
      (random names, same convention as Executives); the pre-migration
      static files (`pastor_about.jpg`, `deacon_james.jpg`, `deacon_eric.jpg`,
      `deaconess_evelyn.jpg`) are orphaned but left in place. Tests:
      `tests/test_leadership.py`.
- [x] Member SMS via Vynfy (`app/vynfy_client.py::send_sms`,
      `app/sms_notifications.py`): welcome text sent best-effort right
      after registration (`app/auth.py::register`); admin **Bulk SMS**
      (section key `sms_broadcast`, People group, `/admin/sms` compose →
      confirm → send, `app/admin_sms.py`) to every Member with a usable
      phone number; and a daily birthday text to members whose
      `Member.date_of_birth` matches today, guarded against double-sending
      by `Member.last_birthday_sms_sent_date`. The birthday send is a
      Flask CLI command, **not** an in-process scheduler (multiple
      Gunicorn workers would each fire it); an operator must add a cron
      entry, e.g.:
      `0 7 * * * cd /path/to/project && /path/to/venv/bin/flask sms send-birthdays`
      Nothing inside the app process triggers it on its own. `Member.
      date_of_birth` is optional, collected at registration or later from
      the member's own profile page, or set by an admin on the member
      form.
- [x] Married-couple anniversary SMS, same shape as the birthday SMS
      above: admin **Married couples** (section key `married_couples`,
      People group, `/admin/married-couples` add/edit/delete,
      `app/admin_married_couples.py`) is pure data entry: husband/wife
      name + phone, wedding date, for couples added "at any time" per
      the owner; model `MarriedCouple` (`app/models.py`). A daily
      `flask sms send-anniversaries` command (also in `app/
      sms_notifications.py`, same `sms_cli` AppGroup as send-birthdays)
      finds couples whose `wedding_date` month/day matches today and
      sends two separate texts, one to `husband_phone`, one to
      `wife_phone`, guarded against double-sending by `MarriedCouple.
      last_anniversary_sms_sent_date`. Also **not** an in-process
      scheduler; needs its own cron entry, e.g.:
      `0 10 * * * cd /path/to/project && /path/to/venv/bin/flask sms send-anniversaries`

## Media compression (`app/media.py`)

Pillow (images) + ffmpeg from the `imageio-ffmpeg` wheel (static binary,
no apt/brew; system `ffmpeg` on PATH is the fallback; neither → audio/video
skipped with a warning). ffprobe is never needed.
- Images: EXIF orientation applied, **all metadata stripped** (EXIF/GPS/
  XMP), downscaled to `MEDIA_IMAGE_MAX_PX` (1920) / avatars
  `MEDIA_AVATAR_MAX_PX` (512), never upscaled; JPEG q82 progressive, PNG
  optimize (transparency kept), WebP q80; animated GIFs left alone;
  decompression bombs (>40 MP) rejected. Replaced only if smaller (a file
  carrying EXIF/GPS is always replaced, for privacy).
- Audio: MP3 → `MEDIA_AUDIO_BITRATE` (96k), mono stays mono, skipped if
  already ≤ ~106 kb/s. Video: H.264 CRF `MEDIA_VIDEO_CRF` (28), ≤1280 px
  wide, yuv420p, AAC 96k / `-an`, faststart, container metadata removed.
  Both need a duration sanity check (±1%) before replacing. Handled
  extensions: `.mp3` / `.mp4 .m4v .mov`; a `.webm` gallery upload is left
  as uploaded (re-encoding it would change format and filename).
- Every swap is temp-file-in-same-dir + `os.replace` (atomic). PDFs never.
- **Upload hooks (call these from any new upload path)**, always AFTER
  the existing validation + save:
  - `media.process_uploaded_image(abs_path, kind='photo'|'avatar')` →
    returns the stored absolute path. **Any JPEG/PNG upload is always
    converted to `.webp`** (`compress_image(..., allow_format_change=True)`;
    WebP handles both photos and opaque/transparent graphics better than
    the format kept, so this superseded an earlier narrower "large opaque
    PNG → JPEG" rule); store the returned basename, never assume the
    original extension. Synchronous, never raises.
  - `media.schedule_compression(abs_path)` → audio/video on a single
    background worker; the original is served until replaced.
  - (`optimise_new_image(abs, rel, max_px)` is the rel-path variant used by
    the existing avatar/testimony/event/e-book-thumbnail helpers.)
  - `MEDIA_COMPRESS_ENABLED` (default on; `False` in TestingConfig).
- Existing files: `flask media compress [--dry-run] [--only images|audio|video]
  [--path DIR ...] [--backup-dir DIR] [--no-backup]` walks static/img,
  uploads, audio, video. Originals backed up to `instance/media_originals/`
  (git-ignored, must be outside static/) with `manifest.json`
  (size+mtime+sha256) so re-runs skip; replaces only on ≥5% savings
  (hero.mp4 ≥10%); favicons and logos/icons <50 KB skipped. Tests:
  `tests/test_media.py`.
- **Static site images** (not uploads): every JPEG/PNG actually referenced
  by a template got a one-off `.webp` sibling generated alongside it
  (`logo3.jpg`, `logo_ag.png`, `logo2.png`, `pastor_home.jpg`, the
  `img/content/*.jpg` set used on the homepage/ministries/events pages,
  and the pre-existing `img/pages/*.jpg` banner set, which had `.webp`
  twins sitting unused until this). Every `<img>` for one of these became
  `<picture><source type="image/webp">...<img ...></picture>`; both
  `style.css` and `admin.css` have `picture { display: contents; }` at
  the top so adding that wrapper never changes layout (grid/flex child
  order, `position: absolute`, etc. all still target the `<img>`
  directly). `app/templates/public/_page_header.html`'s shared banner
  macro does this generically via the Jinja global
  `static_webp_variant(path)` (`app/utils.py`: returns the `.webp`
  sibling's static-relative path only if it exists on disk, else `None`,
  so a missing twin never breaks the page) — this one change covers every
  page that calls `page_header()`, including developer-uploaded hero
  images once they start saving as `.webp` (see above), with no further
  template edits needed. Images with **no** template reference anywhere
  (`logo.jpg`, `pastor1.jpg`, `tag.jpg`, etc.) were left alone: converting
  a file nothing ever loads has no performance effect. Favicons/app icons
  (`favicon*.png`, `apple-touch-icon.png`, `android-chrome-*.png`) and
  email-template images (`logo_url` in `email/*.html`, read by mail
  clients with poor/no WebP support) are deliberately never converted.

## Location

Two deliberately different strings (`app/site_settings.py::DEFAULTS`),
both owner-confirmed; don't collapse them into one field or "fix" one to
match the other:
- `maps_query`: "Triumphant Assemblies Of God, GPFH+9MW, Gbebu Rd, Accra"
  (GPFH+9MW, Gbebu Rd). The real pin: every map embed, "Get directions"
  link and the contact-page iframe's accessible title read this, via
  `maps_embed_url` / `maps_directions_url` / `maps_search_url`
  (`app/site_settings.py`). Don't invent lat/lng coordinates for it.
- `address`: "Dansoman, Accra, Ghana". Display-only text: footer, contact
  page, homepage address block, meta description, JSON-LD
  `streetAddress`. Shown to visitors instead of the GPS/plus-code string,
  but intentionally not what the map/directions actually point to.
