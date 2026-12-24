import pymysql as MySQLdb  # PyMySQL as a drop-in, matching app/__init__.py
import os
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()

# Database connection parameters
HOST = os.getenv('MYSQL_HOST', 'localhost')
USER = os.getenv('MYSQL_USER', 'root')
PASSWORD = os.getenv('MYSQL_PASSWORD', '')
DB = os.getenv('MYSQL_DB', 'Triumphant')


def _member_codes():
    """Load app/member_codes.py by path (it has no Flask imports), so this
    script stays standalone and the code generator has one definition."""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app', 'member_codes.py')
    spec = importlib.util.spec_from_file_location('tag_member_codes', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_column_if_missing(cursor, table, column, ddl):
    """Idempotent ALTER TABLE ADD COLUMN, compatible with older MySQL/MariaDB
    that don't support 'ADD COLUMN IF NOT EXISTS'. Additive only."""
    cursor.execute(
        """SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE table_schema=%s AND table_name=%s AND column_name=%s""",
        (DB, table, column)
    )
    if cursor.fetchone()[0] == 0:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


# Secondary indexes on columns the admin lists / dashboard / public pages
# sort or filter by. Mirrored by the db.Index(...) declarations at the end
# of app/models.py; keep the names in sync.
PERFORMANCE_INDEXES = [
    ('ix_giving_status_created_at', 'giving', '(status, created_at)'),
    ('ix_members_created_at', 'members', '(created_at)'),
    ('ix_contact_messages_created_at', 'contact_messages', '(created_at)'),
    ('ix_prayer_requests_created_at', 'prayer_requests', '(created_at)'),
    ('ix_newsletter_subscribers_subscribed_at', 'newsletter_subscribers', '(subscribed_at)'),
    ('ix_admin_login_logs_login_at', 'admin_login_logs', '(login_at)'),
    ('ix_video_sermons_sermon_date', 'video_sermons', '(sermon_date)'),
    ('ix_audio_sermons_sermon_date', 'audio_sermons', '(sermon_date)'),
]


def add_index_if_missing(cursor, index_name, table, columns_sql):
    """Idempotent CREATE INDEX (MySQL has no 'CREATE INDEX IF NOT EXISTS').
    Additive only."""
    cursor.execute(
        """SELECT COUNT(*) FROM information_schema.STATISTICS
           WHERE table_schema=%s AND table_name=%s AND index_name=%s""",
        (DB, table, index_name)
    )
    if cursor.fetchone()[0] == 0:
        cursor.execute(f"CREATE INDEX {index_name} ON {table} {columns_sql}")
        print(f"✓ Index {index_name} created on {table}")


def init_database():
    """Initialize database and create tables"""
    try:
        # Connect to MySQL
        conn = MySQLdb.connect(
            host=HOST,
            user=USER,
            passwd=PASSWORD
        )
        cursor = conn.cursor()
        
        # Create database if it doesn't exist
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS {DB}")
        cursor.execute(f"USE {DB}")
        
        # Create tables
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS prayer_requests (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL,
                topic VARCHAR(255) NOT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'prayer_requests', 'is_handled',
                               'is_handled TINYINT(1) NOT NULL DEFAULT 0')

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS contact_messages (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL,
                phone VARCHAR(20) NULL,
                subject VARCHAR(255) NOT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'contact_messages', 'phone', 'phone VARCHAR(20) NULL')
        add_column_if_missing(cursor, 'contact_messages', 'is_handled',
                               'is_handled TINYINT(1) NOT NULL DEFAULT 0')

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS newsletter_subscribers (
                id INT AUTO_INCREMENT PRIMARY KEY,
                email VARCHAR(255) NOT NULL UNIQUE,
                subscribed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS giving (
                id INT AUTO_INCREMENT PRIMARY KEY,
                amount DECIMAL(10, 2) NOT NULL,
                giving_type VARCHAR(100) NOT NULL,
                donor_name VARCHAR(255) NOT NULL,
                donor_email VARCHAR(255) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_email (donor_email),
                INDEX idx_type (giving_type)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sermons (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                speaker VARCHAR(255) NOT NULL,
                description TEXT,
                youtube_url VARCHAR(500),
                audio_url VARCHAR(500),
                sermon_date DATE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_date (sermon_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                description TEXT,
                event_date DATETIME NOT NULL,
                location VARCHAR(255),
                image_url VARCHAR(500),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_date (event_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS blog_posts (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                content TEXT NOT NULL,
                category VARCHAR(100),
                author VARCHAR(255),
                image_url VARCHAR(500),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_category (category),
                INDEX idx_date (created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS testimonies (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                testimony TEXT NOT NULL,
                image_url VARCHAR(500),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_date (created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        # Testimony photos + member submissions with moderation (additive).
        # status DEFAULT 'approved' keeps every existing row public.
        add_column_if_missing(cursor, 'testimonies', 'image_filename', 'image_filename VARCHAR(500) NULL')
        add_column_if_missing(cursor, 'testimonies', 'status',
                              "status VARCHAR(20) NOT NULL DEFAULT 'approved'")
        add_column_if_missing(cursor, 'testimonies', 'member_id', 'member_id INT NULL')
        add_column_if_missing(cursor, 'testimonies', 'submitted_at', 'submitted_at DATETIME NULL')
        add_column_if_missing(cursor, 'testimonies', 'reviewed_at', 'reviewed_at DATETIME NULL')
        add_column_if_missing(cursor, 'testimonies', 'reviewed_by_admin_id', 'reviewed_by_admin_id INT NULL')
        add_index_if_missing(cursor, 'idx_testimonies_status', 'testimonies', '(status, created_at)')

        # ============ CMS: admin / member / management-dashboard tables ============
        # All additive. Never drop or truncate a table here.

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admins (
                id INT AUTO_INCREMENT PRIMARY KEY,
                username VARCHAR(100) NOT NULL UNIQUE,
                email VARCHAR(255) NOT NULL UNIQUE,
                password_hash VARCHAR(255) NOT NULL,
                reset_token VARCHAR(255),
                reset_token_expires_at DATETIME,
                last_login_at DATETIME,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS members (
                id INT AUTO_INCREMENT PRIMARY KEY,
                full_name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL UNIQUE,
                phone VARCHAR(50),
                password_hash VARCHAR(255) NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                avatar_filename VARCHAR(255),
                reset_token VARCHAR(255),
                reset_token_expires_at DATETIME,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                INDEX idx_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'members', 'avatar_filename', 'avatar_filename VARCHAR(255) NULL')
        # Member ID (app/member_codes.py). UNIQUE (MySQL allows many NULLs,
        # so the ALTER works on existing rows), then every member without
        # one is backfilled: one guarded UPDATE per row, idempotent.
        add_column_if_missing(cursor, 'members', 'member_code', 'member_code VARCHAR(12) NULL UNIQUE')
        filled = _member_codes().backfill_member_codes(conn, placeholder='%s')
        if filled:
            print(f"✓ Member IDs assigned to {filled} existing member(s)")
        # Optional date of birth (registration form + member profile page)
        # and the idempotency guard for `flask sms send-birthdays`, see
        # app/sms_notifications.py.
        add_column_if_missing(cursor, 'members', 'date_of_birth', 'date_of_birth DATE NULL')
        add_column_if_missing(cursor, 'members', 'last_birthday_sms_sent_date',
                              'last_birthday_sms_sent_date DATE NULL')
        # Which ministry this member said they'd like to join at registration
        # (optional, single choice). The FK constraint itself is added
        # further down, once the `ministries` table exists.
        add_column_if_missing(cursor, 'members', 'ministry_id', 'ministry_id INT NULL')

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS video_sermons (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                preacher VARCHAR(255) NOT NULL,
                youtube_url VARCHAR(500) NOT NULL,
                message TEXT,
                sermon_date DATE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_date (sermon_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS audio_sermons (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                preacher VARCHAR(255) NOT NULL,
                audio_path VARCHAR(500) NOT NULL,
                message TEXT,
                sermon_date DATE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_date (sermon_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS devotions (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                quote VARCHAR(500) NULL,
                quote_theme VARCHAR(500) NOT NULL,
                writer_name VARCHAR(255) NOT NULL,
                reflection TEXT NOT NULL,
                prayer_points TEXT NULL,
                declaration TEXT NOT NULL,
                devotion_date DATE NOT NULL UNIQUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_devotion_date (devotion_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'devotions', 'prayer_points', 'prayer_points TEXT NULL')
        add_column_if_missing(cursor, 'devotions', 'quote', 'quote VARCHAR(500) NULL')

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ebooks (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                author VARCHAR(255) NOT NULL,
                category VARCHAR(20) NOT NULL,
                summary TEXT,
                file_path VARCHAR(500),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_category (category)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'ebooks', 'thumbnail_filename', 'thumbnail_filename VARCHAR(500) NULL')

        # Admin-managed e-book categories (owner request), superseding the
        # old fixed 'worship'/'leadership' strings. Additive only: the old
        # `category` column stays (never dropped), just widened to NULL
        # since new rows no longer write to it. scripts/migrate_ebook_categories.py
        # (ORM, idempotent) seeds the category rows and backfills category_id
        # on existing ebooks.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ebook_categories (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(100) NOT NULL,
                slug VARCHAR(100) NOT NULL UNIQUE,
                description TEXT,
                display_order INT NOT NULL DEFAULT 0,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'ebooks', 'category_id', 'category_id INT NULL')
        add_column_if_missing(cursor, 'ebooks', 'is_free', 'is_free BOOLEAN NOT NULL DEFAULT TRUE')
        add_column_if_missing(cursor, 'ebooks', 'price_ghs', 'price_ghs DECIMAL(10, 2) NULL')
        # Loosen (never narrow) the old column so inserts that no longer set
        # it keep working; safe to re-run (idempotent, widening only).
        cursor.execute("ALTER TABLE ebooks MODIFY COLUMN category VARCHAR(20) NULL")
        add_index_if_missing(cursor, 'idx_ebooks_category_id', 'ebooks', '(category_id)')
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
            WHERE table_schema=%s AND table_name='ebooks' AND constraint_name='fk_ebooks_category'
        """, (DB,))
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE ebooks
                ADD CONSTRAINT fk_ebooks_category FOREIGN KEY (category_id) REFERENCES ebook_categories(id)
            """)

        # One row per Paystack-paid e-book purchase/download grant (guest
        # purchases allowed, member_id NULL, same shape as 'giving').
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ebook_purchases (
                id INT AUTO_INCREMENT PRIMARY KEY,
                ebook_id INT NOT NULL,
                member_id INT NULL,
                email VARCHAR(255) NOT NULL,
                paystack_reference VARCHAR(255) UNIQUE,
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_ebook_purchases_ebook (ebook_id),
                INDEX idx_ebook_purchases_email (email)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
            WHERE table_schema=%s AND table_name='ebook_purchases' AND constraint_name='fk_ebook_purchases_ebook'
        """, (DB,))
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE ebook_purchases
                ADD CONSTRAINT fk_ebook_purchases_ebook FOREIGN KEY (ebook_id) REFERENCES ebooks(id)
            """)
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
            WHERE table_schema=%s AND table_name='ebook_purchases' AND constraint_name='fk_ebook_purchases_member'
        """, (DB,))
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE ebook_purchases
                ADD CONSTRAINT fk_ebook_purchases_member FOREIGN KEY (member_id) REFERENCES members(id)
            """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS live_stream_settings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                is_live BOOLEAN NOT NULL DEFAULT FALSE,
                youtube_url VARCHAR(500),
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        # Pick a broadcast platform per-stream ('youtube'|'facebook') instead
        # of YouTube-only; facebook_url mirrors youtube_url for the other
        # platform's link.
        add_column_if_missing(cursor, 'live_stream_settings', 'platform',
                               "platform VARCHAR(20) NOT NULL DEFAULT 'youtube'")
        add_column_if_missing(cursor, 'live_stream_settings', 'facebook_url',
                               'facebook_url VARCHAR(500) NULL')

        # Extend 'admins' additively: role distinguishes 'admin' vs 'developer' vs 'pastor'
        # accounts (same dashboard access, different identity), avatar_filename
        # is an optional profile photo.
        add_column_if_missing(cursor, 'admins', 'role',
                               "role VARCHAR(20) NOT NULL DEFAULT 'admin'")
        add_column_if_missing(cursor, 'admins', 'avatar_filename',
                               'avatar_filename VARCHAR(255) NULL')

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admin_login_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                admin_id INT NOT NULL,
                login_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                ip_address VARCHAR(64),
                INDEX idx_admin (admin_id),
                CONSTRAINT fk_login_log_admin FOREIGN KEY (admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Newsletters written in the admin and sent as Resend Broadcasts
        # (app/admin_newsletter.py). status: draft|sending|sent|failed.
        # mailchimp_campaign_id is a leftover from the first (Mailchimp)
        # version, kept unused; provider/provider_message_id replace it.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS newsletter_campaigns (
                id INT AUTO_INCREMENT PRIMARY KEY,
                subject VARCHAR(150) NOT NULL,
                preview_text VARCHAR(150) NULL,
                body_text TEXT NOT NULL,
                cta_label VARCHAR(40) NULL,
                cta_url VARCHAR(500) NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'draft',
                mailchimp_campaign_id VARCHAR(64) NULL,
                author_admin_id INT NULL,
                recipient_count INT NULL,
                error TEXT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                sent_at DATETIME NULL,
                INDEX idx_newsletter_status (status),
                CONSTRAINT fk_newsletter_author FOREIGN KEY (author_admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_column_if_missing(cursor, 'newsletter_campaigns', 'provider',
                               'provider VARCHAR(20) NULL')
        add_column_if_missing(cursor, 'newsletter_campaigns', 'provider_message_id',
                               'provider_message_id VARCHAR(64) NULL')
        add_column_if_missing(cursor, 'newsletter_campaigns', 'sending_started_at',
                               'sending_started_at DATETIME NULL')
        # Optional PDF attachment: Resend's Broadcasts API can't carry a raw
        # attachment, so this stores the path to a static file the sent
        # email links to instead (app/admin_newsletter.py).
        add_column_if_missing(cursor, 'newsletter_campaigns', 'pdf_attachment_path',
                               'pdf_attachment_path VARCHAR(500) NULL')

        # Per-section admin permissions + soft deactivation.
        # permissions: JSON list of section keys (app/models.py ADMIN_SECTION_KEYS).
        #   NULL = role default: developer/pastor always get every section, and
        #   existing 'admin' rows keep the full access they had before this column.
        # is_active: FALSE = deactivated (can't sign in); rows are never deleted.
        add_column_if_missing(cursor, 'admins', 'permissions', 'permissions TEXT NULL')
        add_column_if_missing(cursor, 'admins', 'is_active',
                               'is_active BOOLEAN NOT NULL DEFAULT TRUE')

        # Audit trail for account management (created / role / permissions /
        # activated / deactivated), shown on each account's edit page.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS admin_account_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                admin_id INT NOT NULL,
                changed_by_id INT NULL,
                action VARCHAR(50) NOT NULL,
                details TEXT,
                changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_account_log_admin (admin_id),
                CONSTRAINT fk_account_log_admin FOREIGN KEY (admin_id) REFERENCES admins(id),
                CONSTRAINT fk_account_log_changed_by FOREIGN KEY (changed_by_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Editable site information (developer/pastor only, /admin/site-settings).
        # Key/value, value JSON-encoded; keys missing here fall back to
        # app/site_settings.py::DEFAULTS, so no seed rows are needed.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS site_settings (
                setting_key VARCHAR(64) NOT NULL PRIMARY KEY,
                setting_value TEXT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_by_id INT NULL,
                CONSTRAINT fk_site_settings_admin FOREIGN KEY (updated_by_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        # Audit trail of site-settings saves (who / when / which fields).
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS site_settings_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                admin_id INT NULL,
                changed_fields TEXT NULL,
                changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_site_settings_logs_changed_at (changed_at),
                CONSTRAINT fk_site_settings_logs_admin FOREIGN KEY (admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Developer-only integration credentials (/admin/integrations).
        # value_encrypted is a Fernet token (app/integrations.py), never
        # plaintext. Missing keys fall back to .env.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS integration_settings (
                id INT AUTO_INCREMENT PRIMARY KEY,
                setting_key VARCHAR(64) NOT NULL UNIQUE,
                value_encrypted TEXT NULL,
                is_secret BOOLEAN NOT NULL DEFAULT FALSE,
                updated_by_admin_id INT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT fk_integration_settings_admin FOREIGN KEY (updated_by_admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        # Audit trail of integration changes: key name / action / who / when,
        # never the value.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS integration_setting_logs (
                id INT AUTO_INCREMENT PRIMARY KEY,
                setting_key VARCHAR(64) NOT NULL,
                action VARCHAR(20) NOT NULL,
                admin_id INT NULL,
                changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_integration_setting_logs_changed_at (changed_at),
                CONSTRAINT fk_integration_setting_logs_admin FOREIGN KEY (admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Church executives for the About page (picture, full name, role
        # only), managed under the 'executives' permission
        # (app/admin_executives.py). Starts empty: the owner adds the real
        # people from the dashboard; nothing is seeded here.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS church_executives (
                id INT AUTO_INCREMENT PRIMARY KEY,
                full_name VARCHAR(255) NOT NULL,
                role_title VARCHAR(255) NOT NULL,
                photo_filename VARCHAR(500) NULL,
                display_order INT NOT NULL DEFAULT 0,
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                created_at DATETIME NULL,
                updated_at DATETIME NULL,
                INDEX idx_church_executives_public (is_published, display_order)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # "Our leadership team" board for the About page (full profile:
        # role pill, title, tags, bio, optional scripture, optional contact
        # email), managed only by developer + pastor (app/admin_leadership.py,
        # never a grantable 'admin' section). Starts empty; migrated from
        # the previously hand-written about.html block by the owner.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS leadership_members (
                id INT AUTO_INCREMENT PRIMARY KEY,
                full_name VARCHAR(255) NOT NULL,
                role_pill VARCHAR(255) NOT NULL,
                title VARCHAR(255) NOT NULL,
                tags TEXT NULL,
                bio TEXT NOT NULL,
                scripture_text TEXT NULL,
                scripture_citation VARCHAR(255) NULL,
                contact_email VARCHAR(255) NULL,
                photo_filename VARCHAR(500) NULL,
                display_order INT NOT NULL DEFAULT 0,
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                created_at DATETIME NULL,
                updated_at DATETIME NULL,
                INDEX idx_leadership_members_public (is_published, display_order)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Church ministries for the public /ministries page + "know more"
        # detail pages (/ministries/<slug>), managed under the 'ministries'
        # permission (app/admin_ministries.py). slug is URL-safe and unique;
        # starts empty: the owner (via the real admin add route) seeds the
        # initial ministries described on the old static page.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS ministries (
                id INT AUTO_INCREMENT PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                slug VARCHAR(255) NOT NULL UNIQUE,
                short_description TEXT NOT NULL,
                detail_content TEXT NULL,
                image_filename VARCHAR(500) NULL,
                icon VARCHAR(100) NULL,
                display_order INT NOT NULL DEFAULT 0,
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                created_at DATETIME NULL,
                updated_at DATETIME NULL,
                INDEX idx_ministries_public (is_published, display_order)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        add_index_if_missing(cursor, 'idx_members_ministry_id', 'members', '(ministry_id)')
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
            WHERE table_schema=%s AND table_name='members' AND constraint_name='fk_members_ministry'
        """, (DB,))
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE members
                ADD CONSTRAINT fk_members_ministry FOREIGN KEY (ministry_id)
                    REFERENCES ministries(id) ON DELETE SET NULL
            """)

        # Public /gallery (photos + videos), managed under the 'gallery'
        # section that every admin account always has (app/admin_gallery.py).
        # Paths are relative to app/static/ (uploads/gallery/...). Starts
        # empty: nothing is seeded.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS gallery_photos (
                id INT AUTO_INCREMENT PRIMARY KEY,
                image_filename VARCHAR(500) NOT NULL,
                caption VARCHAR(255) NULL,
                album VARCHAR(100) NULL,
                taken_on DATE NULL,
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                uploaded_by_admin_id INT NULL,
                created_at DATETIME NULL,
                INDEX idx_gallery_photos_public (is_published, created_at),
                INDEX idx_gallery_photos_album (album),
                CONSTRAINT fk_gallery_photos_admin FOREIGN KEY (uploaded_by_admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS gallery_videos (
                id INT AUTO_INCREMENT PRIMARY KEY,
                title VARCHAR(255) NOT NULL,
                description TEXT NULL,
                source VARCHAR(10) NOT NULL DEFAULT 'youtube',
                youtube_url VARCHAR(500) NULL,
                video_filename VARCHAR(500) NULL,
                poster_filename VARCHAR(500) NULL,
                taken_on DATE NULL,
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                uploaded_by_admin_id INT NULL,
                created_at DATETIME NULL,
                INDEX idx_gallery_videos_public (is_published, created_at),
                CONSTRAINT fk_gallery_videos_admin FOREIGN KEY (uploaded_by_admin_id) REFERENCES admins(id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Married couples, keyed in by hand under the 'married_couples'
        # section (app/admin_married_couples.py), so each gets an automatic
        # wedding-anniversary SMS (`flask sms send-anniversaries`, app/
        # sms_notifications.py), same idempotency guard as the Member
        # birthday SMS. Not linked to Member by foreign key.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS married_couples (
                id INT AUTO_INCREMENT PRIMARY KEY,
                husband_name VARCHAR(255) NOT NULL,
                husband_phone VARCHAR(50) NOT NULL,
                wife_name VARCHAR(255) NOT NULL,
                wife_phone VARCHAR(50) NOT NULL,
                wedding_date DATE NOT NULL,
                last_anniversary_sms_sent_date DATE NULL,
                created_at DATETIME NULL,
                INDEX idx_married_couples_wedding_date (wedding_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Public /volunteer form submissions ("I'd like to serve" signups),
        # optionally tied to a published Ministry row. ministry_id is NULL
        # for "Other / not sure yet" and ON DELETE SET NULL so deleting a
        # ministry never fails or orphans this table. Admin triage under
        # the 'volunteer_applications' permission (app/admin_volunteers.py):
        # status moves new -> contacted -> archived (or back). Starts empty.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS volunteer_applications (
                id INT AUTO_INCREMENT PRIMARY KEY,
                full_name VARCHAR(255) NOT NULL,
                email VARCHAR(255) NOT NULL,
                phone VARCHAR(20) NULL,
                ministry_id INT NULL,
                availability_note TEXT NULL,
                message TEXT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'new',
                created_at DATETIME NULL,
                INDEX idx_volunteer_applications_created_at (created_at),
                INDEX idx_volunteer_applications_status (status),
                CONSTRAINT fk_volunteer_applications_ministry FOREIGN KEY (ministry_id)
                    REFERENCES ministries(id) ON DELETE SET NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)

        # Church events for the public /events page (admin CRUD under the
        # 'events' permission). The 'events' table is created further up with
        # the original columns (event_date, image_url); extend it additively.
        # Legacy columns stay: event_date is NOT NULL, so the app writes
        # start_at into it too (app/admin_manage.py::_apply_event_form), and
        # image_url stays as a fallback image (Event.image_src).
        add_column_if_missing(cursor, 'events', 'start_at', 'start_at DATETIME NULL')
        add_column_if_missing(cursor, 'events', 'end_at', 'end_at DATETIME NULL')
        add_column_if_missing(cursor, 'events', 'image_filename', 'image_filename VARCHAR(500) NULL')
        add_column_if_missing(cursor, 'events', 'is_published',
                               'is_published BOOLEAN NOT NULL DEFAULT TRUE')
        add_column_if_missing(cursor, 'events', 'updated_at', 'updated_at DATETIME NULL')
        # Backfill (idempotent: only touches rows not yet filled).
        cursor.execute(
            "UPDATE events SET start_at = event_date "
            "WHERE start_at IS NULL AND event_date IS NOT NULL"
        )
        # Local static paths in image_url ('/static/x.jpg' or 'uploads/x.jpg')
        # move into image_filename (relative to static/); external http(s)
        # URLs stay in image_url and are rendered via Event.image_src.
        cursor.execute(
            "UPDATE events SET image_filename = SUBSTRING(image_url, 9) "
            "WHERE image_filename IS NULL AND image_url LIKE '/static/%'"
        )
        cursor.execute(
            "UPDATE events SET image_filename = image_url "
            "WHERE image_filename IS NULL AND image_url IS NOT NULL AND image_url <> '' "
            "AND image_url NOT LIKE 'http://%' AND image_url NOT LIKE 'https://%' "
            "AND image_url NOT LIKE '/%'"
        )

        # Extend the existing 'giving' table additively for member linkage + Paystack tracking.
        add_column_if_missing(cursor, 'giving', 'paystack_reference',
                               'paystack_reference VARCHAR(255) UNIQUE')
        add_column_if_missing(cursor, 'giving', 'status',
                               "status VARCHAR(20) NOT NULL DEFAULT 'pending'")
        add_column_if_missing(cursor, 'giving', 'member_id',
                               'member_id INT NULL')

        # Add the FK separately (can't easily "IF NOT EXISTS" a constraint across
        # MySQL/MariaDB versions), so check information_schema first.
        cursor.execute("""
            SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
            WHERE table_schema=%s AND table_name='giving' AND constraint_name='fk_giving_member'
        """, (DB,))
        if cursor.fetchone()[0] == 0:
            cursor.execute("""
                ALTER TABLE giving
                ADD CONSTRAINT fk_giving_member FOREIGN KEY (member_id) REFERENCES members(id)
            """)

        # Seed the singleton live-stream settings row (id=1). Never inserted again,
        # never deleted: the app only ever UPDATEs this one row.
        cursor.execute("SELECT COUNT(*) FROM live_stream_settings")
        if cursor.fetchone()[0] == 0:
            cursor.execute(
                "INSERT INTO live_stream_settings (is_live, youtube_url) VALUES (FALSE, NULL)"
            )

        # Seed a starter reading list for the Worship/Leadership blog pages,
        # once: title/author/summary only, no attached file. Real, publicly
        # known titles are fine to *list* (that's just a bibliography); the
        # admin uploads an actual file later only for books they have the
        # rights to distribute (see CLAUDE.md).
        cursor.execute("SELECT COUNT(*) FROM ebooks")
        if cursor.fetchone()[0] == 0:
            starter_ebooks = [
                ('Worship Matters', 'Bob Kauflin', 'worship',
                 'A foundational guide for anyone who leads music in a church, exploring how '
                 'worship leadership should flow from a right understanding of God and the gospel, '
                 'not just musical skill.'),
                ('The Air I Breathe: Worship as a Way of Life', 'Louie Giglio', 'worship',
                 'Makes the case that worship is not confined to a Sunday song set. It is the '
                 'air a believer breathes in every area of life, from work to rest to relationships.'),
                ('Desiring God: Meditations of a Christian Hedonist', 'John Piper', 'worship',
                 'Argues that pursuing joy in God is not opposed to worshiping Him; it is the '
                 'heart of true worship, reframing holiness as delight rather than duty.'),
                ('Real Worship: Playgrounds, Rituals, and Renewal', 'Warren W. Wiersbe', 'worship',
                 'A classic, searching look at what genuine worship requires beneath the surface '
                 'of routine and religious habit.'),
                ('Unceasing Worship: Biblical Perspectives on Worship and the Arts', 'Harold Best', 'worship',
                 'Explores worship as a continuous outpouring of the whole life, and what that '
                 'means for how the church engages music and the arts.'),
                ('Spiritual Leadership', 'J. Oswald Sanders', 'leadership',
                 'A widely-read classic on the character, calling, and cost of leading others '
                 'in ministry, and on what sets spiritual leadership apart from leadership in general.'),
                ('The 21 Irrefutable Laws of Leadership', 'John C. Maxwell', 'leadership',
                 'Foundational, practical leadership principles that apply as much to church '
                 'ministry teams as to the workplace.'),
                ('Leaders Eat Last', 'Simon Sinek', 'leadership',
                 'Examines how leaders build genuine trust and loyalty by putting the needs of '
                 'their people first: a servant-leadership case study outside the pulpit.'),
                ('The Serving Leader', 'Ken Jennings & John Stahl-Wert', 'leadership',
                 'A short parable-style book making the case that the most effective leaders '
                 'lead by serving. It applies directly to leading in church, career, or family.'),
                ('Developing the Leader Within You', 'John C. Maxwell', 'leadership',
                 'A practical starting point for anyone discovering and growing their own '
                 'capacity to lead, whatever field or calling they are in.'),
            ]
            cursor.executemany(
                "INSERT INTO ebooks (title, author, category, summary) VALUES (%s, %s, %s, %s)",
                starter_ebooks
            )

        # Seed sample member testimonies, once: clearly-fabricated sample
        # copy (per the site owner's request), not real people's words.
        cursor.execute("SELECT COUNT(*) FROM testimonies")
        if cursor.fetchone()[0] == 0:
            starter_testimonies = [
                ('Ama Mensah',
                 "My life changed completely when I gave my life to Christ at TAG. The love, "
                 "support, and spiritual guidance I've received from this church family has been "
                 "transformational. I went from a life of despair to a life filled with purpose, "
                 "joy, and hope. I'm forever grateful to God and to this wonderful church."),
                ('Kwame Asante',
                 "TAG has been instrumental in my spiritual journey. The powerful sermons, caring "
                 "community, and active ministries have helped me grow in my faith and discover my "
                 "purpose. I've made lifelong friendships and found a true church family."),
                ('Abena Owusu',
                 "Joining TAG was the best decision I ever made. The pastoral care, Bible-based "
                 "teaching, and loving community have strengthened my faith immensely. I've "
                 "witnessed God's faithfulness in my life and seen Him work miracles."),
                ('Efua Boateng',
                 "After years of struggling with anxiety, the prayer team at TAG stood with me "
                 "week after week. Today I walk in a peace I never thought was possible, and I "
                 "know it was God working through this church."),
                ('Kojo Antwi',
                 "I came to TAG after a difficult season of unemployment and financial hardship. "
                 "Through the encouragement of this church and God's faithfulness, I found not "
                 "just a job but a renewed sense of purpose and direction for my life."),
                ('Yaa Asantewaa',
                 "My marriage was falling apart before we joined the couples' fellowship at TAG. "
                 "The godly counsel and the example of other couples in this church restored our "
                 "home. We are stronger and more in love than ever."),
                ('Nana Yeboah',
                 "As a young person, I struggled to find direction until I joined the youth "
                 "ministry at TAG. The mentorship I received here shaped who I am today. I found "
                 "my calling and a family that continues to walk with me."),
            ]
            cursor.executemany(
                "INSERT INTO testimonies (name, testimony) VALUES (%s, %s)",
                starter_testimonies
            )

        for index_name, table, columns_sql in PERFORMANCE_INDEXES:
            add_index_if_missing(cursor, index_name, table, columns_sql)

        # Seed default admin/developer accounts, one time each, keyed on
        # email/username (both are UNIQUE columns) so re-running after the
        # admins table already has rows never collides with an existing
        # account: it just skips seeding that one and leaves it alone.
        # There is deliberately NO fallback password: if *_DEFAULT_PASSWORD
        # isn't set in .env, that account is simply not seeded (a hardcoded
        # default in a public repo is a known credential).
        def seed_account_if_missing(role, username_env, email_env, password_env,
                                     default_username, default_email):
            username = os.getenv(username_env, default_username)
            email = os.getenv(email_env, default_email)
            password = os.getenv(password_env, '')
            if len(password) < 12:
                print(f"⚠ Not seeding the {role} account: set {password_env} in .env "
                      f"(at least 12 characters) and re-run init_db.py to create it.")
                return

            cursor.execute(
                "SELECT COUNT(*) FROM admins WHERE email = %s OR username = %s",
                (email, username)
            )
            if cursor.fetchone()[0] == 0:
                cursor.execute("""
                    INSERT INTO admins (username, email, password_hash, role)
                    VALUES (%s, %s, %s, %s)
                """, (username, email, generate_password_hash(password), role))
                print(f"✓ Default {role} account created: username: {username}, "
                      f"email: {email}. Log in and change the password immediately.")
            else:
                print(f"• Skipped seeding {role} account: username '{username}' or "
                      f"email '{email}' already in use by an existing account.")

        seed_account_if_missing(
            'admin', 'ADMIN_DEFAULT_USERNAME', 'ADMIN_DEFAULT_EMAIL', 'ADMIN_DEFAULT_PASSWORD',
            'admin', 'admin@triumphantag.com'
        )
        seed_account_if_missing(
            'developer', 'DEVELOPER_DEFAULT_USERNAME', 'DEVELOPER_DEFAULT_EMAIL',
            'DEVELOPER_DEFAULT_PASSWORD', 'developer', 'developer@triumphantag.com'
        )
        seed_account_if_missing(
            'pastor', 'PASTOR_DEFAULT_USERNAME', 'PASTOR_DEFAULT_EMAIL',
            'PASTOR_DEFAULT_PASSWORD', 'pastor', 'pastor@triumphantag.com'
        )

        conn.commit()
        cursor.close()
        conn.close()
        
        print("✓ Database initialized successfully!")
        print(f"✓ Database '{DB}' created with all tables")
        
    except MySQLdb.Error as e:
        print(f"✗ Database error: {e}")
    except Exception as e:
        print(f"✗ Error: {e}")

if __name__ == '__main__':
    init_database()