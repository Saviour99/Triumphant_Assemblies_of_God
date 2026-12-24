"""
Flask Application Factory
Initializes and configures the TAG Church website application
"""

import pymysql
pymysql.install_as_MySQLdb()  # Use pymysql as a drop-in

from flask import Flask, session, request as _request
from flask_sqlalchemy import SQLAlchemy
from flask_caching import Cache
from flask_compress import Compress
from flask_talisman import Talisman
from flask_login import LoginManager
from flask_wtf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import os
import logging
from logging.handlers import RotatingFileHandler

# Initialize extensions
db = SQLAlchemy()
cache = Cache()
compress = Compress()
login_manager = LoginManager()
csrf = CSRFProtect()


def _rate_limit_key():
    """Client IP for rate limiting: CF-Connecting-IP when CLOUDFLARE_PROXY
    is on (otherwise every visitor would share Cloudflare's edge IP)."""
    from app.security import client_ip
    try:
        return client_ip()
    except RuntimeError:
        return get_remote_address()


# Generous default so normal browsing (page + assets) is never throttled;
# write/auth endpoints carry their own tighter limits. Static files exempt.
limiter = Limiter(
    key_func=_rate_limit_key,
    default_limits=['600 per hour', '120 per minute'],
    default_limits_exempt_when=lambda: _request.endpoint == 'static',
)

def create_app(config_name='development'):
    """
    Application factory function
    Creates and configures the Flask application
    
    Args:
        config_name: Configuration environment (development, production, testing)
    
    Returns:
        Flask application instance
    """
    app = Flask(__name__)
    
    # Load configuration
    from config import config
    app.config.from_object(config[config_name])
    # Production refuses to start without a real SECRET_KEY / SITE_URL and
    # derives TRUSTED_HOSTS (Host-header allow-list) from SITE_URL.
    config[config_name].init_app(app)

    if app.config.get('TRUST_PROXY'):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    # Initialize extensions
    db.init_app(app)
    cache.init_app(app)
    compress.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)

    login_manager.init_app(app)
    login_manager.session_protection = 'strong'

    @login_manager.user_loader
    def load_user(compound_id):
        from app.models import Admin, Member
        try:
            kind, raw_id = compound_id.split(':', 1)
        except ValueError:
            return None
        try:
            pk = int(raw_id)
        except ValueError:
            return None
        if kind == 'admin':
            user = db.session.get(Admin, pk)
        elif kind == 'member':
            user = db.session.get(Member, pk)
        else:
            return None
        # Drop the session if the account was deactivated, or if its
        # password changed since this session logged in (the session
        # carries a fingerprint of the password hash, see app/security.py).
        if user is None or not user.is_active:
            return None
        from app.security import fingerprints_match
        if not fingerprints_match(session.get('_pw_fp'), user.password_hash):
            return None
        return user

    @login_manager.unauthorized_handler
    def unauthorized():
        from flask import request, redirect, url_for
        if request.path.startswith(app.config['ADMIN_URL_PREFIX']):
            return redirect(url_for('admin.login', next=request.path))
        return redirect(url_for('auth.login', next=request.path))

    # Security headers with Talisman
    Talisman(app,
        force_https=app.config.get('FORCE_HTTPS', False),
        strict_transport_security=True,
        strict_transport_security_max_age=31536000,
        content_security_policy={
            'default-src': "'self'",
            'object-src': "'none'",
            'base-uri': "'self'",
            'form-action': ["'self'", "checkout.paystack.com"],
            'frame-ancestors': "'self'",
            'media-src': "'self'",
            'script-src': ["'self'", "cdn.jsdelivr.net", "cdnjs.cloudflare.com", "www.youtube.com", "s.ytimg.com", "js.paystack.co"],
            'style-src': ["'self'", "'unsafe-inline'", "fonts.googleapis.com", "cdn.jsdelivr.net", "cdnjs.cloudflare.com"],
            'font-src': ["'self'", "fonts.gstatic.com", "cdnjs.cloudflare.com"],
            'img-src': ["'self'", "data:", "https:", "source.unsplash.com"],
            # www.google.com = the keyless Maps embed (site_settings.maps_embed_url;
            # /maps?...&output=embed redirects within www.google.com/maps/embed).
            # www.facebook.com = the keyless Facebook Live video-plugin embed
            # (facebook_embed_url), same pattern as the Maps embed.
            'frame-src': ["'self'", "www.youtube.com", "www.google.com", "www.facebook.com", "checkout.paystack.com"],
            'connect-src': ["'self'", "api.paystack.co", "checkout.paystack.com"],
        }
    )

    # Register blueprints
    from app.routes import main_bp, api_bp
    from app.admin import admin_bp
    from app.auth import auth_bp
    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp, url_prefix='/api')
    app.register_blueprint(admin_bp, url_prefix=app.config['ADMIN_URL_PREFIX'])
    app.register_blueprint(auth_bp)

    # `flask media compress [--dry-run] ...`, see app/media.py
    from app.media import media_cli
    app.cli.add_command(media_cli)

    # `flask sms send-birthdays`, see app/sms_notifications.py (meant to
    # be invoked once a day by an external cron job; nothing in the app
    # process itself triggers it).
    from app.sms_notifications import sms_cli
    app.cli.add_command(sms_cli)

    # Uploaded audio lives under this folder; created idempotently (never
    # removed/recreated destructively) since it isn't checked into git.
    os.makedirs(os.path.join(app.config['UPLOAD_FOLDER'], 'audio'), exist_ok=True)

    # Admin sessions get a shorter idle timeout than the general 7-day
    # "remember me" style session used elsewhere, plus an absolute cap.
    # Background polling (dashboard auto-refresh) must not count as
    # activity, or an unattended dashboard tab would never time out.
    BACKGROUND_POLL_ENDPOINTS = {'admin.recent_activity', 'admin.chart_data'}

    @app.before_request
    def enforce_admin_session_timeout():
        from flask import request
        from flask_login import current_user, logout_user
        import time
        if not request.path.startswith(app.config['ADMIN_URL_PREFIX']):
            return
        from app.models import Admin
        if current_user.is_authenticated and isinstance(current_user, Admin):
            now = time.time()
            last_seen = session.get('admin_last_seen')
            login_at = session.get('admin_login_at')
            if login_at is None:
                # Session from before the absolute cap existed: start it now.
                login_at = session['admin_login_at'] = now
            idle_timeout = app.config['ADMIN_SESSION_LIFETIME'].total_seconds()
            absolute_timeout = app.config['ADMIN_ABSOLUTE_SESSION_LIFETIME'].total_seconds()
            if (last_seen and (now - last_seen) > idle_timeout) or (now - login_at) > absolute_timeout:
                logout_user()
                session.clear()
                return
            is_background_poll = (
                request.endpoint in BACKGROUND_POLL_ENDPOINTS
                or request.headers.get('X-Background-Poll') == '1'
            )
            if not is_background_poll or last_seen is None:
                session['admin_last_seen'] = now

    # Strip/replace headers that fingerprint the stack (framework, language,
    # WSGI server version) for anyone inspecting Network > Response Headers.
    # Werkzeug's dev server and gunicorn both default to a revealing
    # "Server: Werkzeug/x.x Python/3.x" / "Server: gunicorn/x.x" value;
    # overriding it here replaces whatever the WSGI layer would otherwise
    # send (it only injects its own Server header when the app hasn't
    # already set one).
    @app.after_request
    def _hide_stack_fingerprint(response):
        response.headers['Server'] = 'TAG-Web'
        response.headers.pop('X-Powered-By', None)
        return response

    # Error handlers
    def _wants_json():
        """True for /api/ callers and for anything under the admin prefix
        (JSON fetch() endpoints, and internal admin-only edge cases like a
        Member account hitting an admin route, never worth a branded
        public page, and admin/base.html's sidebar assumes an Admin
        current_user it may not have at this point). Keeps the exact
        pre-existing behaviour there. Everything else is a public-site or
        member-facing browser hit, which gets the branded HTML page below
        instead of a raw JSON body."""
        return (_request.path.startswith('/api/')
                or _request.path.startswith(app.config['ADMIN_URL_PREFIX'] + '/'))

    def _error_page(code, heading, message):
        from flask import render_template
        return render_template('public/error.html', code=code, heading=heading, message=message), code

    @app.errorhandler(404)
    def not_found_error(error):
        """Handle 404 errors"""
        if _wants_json():
            return {'error': 'Page not found'}, 404
        return _error_page(404, 'Page not found',
                            "The page you're looking for doesn't exist or may have moved.")

    @app.errorhandler(500)
    def internal_error(error):
        """Handle 500 errors"""
        db.session.rollback()
        app.logger.error(f'Server Error: {error}')
        if _wants_json():
            return {'error': 'Internal server error'}, 500
        return _error_page(500, 'Something went wrong',
                            "We've hit an unexpected error. Please try again in a moment.")

    @app.errorhandler(403)
    def forbidden_error(error):
        """Handle 403 errors"""
        if _wants_json():
            return {'error': 'Access forbidden'}, 403
        return _error_page(403, 'Access forbidden',
                            "You don't have permission to view this page.")

    @app.errorhandler(413)
    def file_too_large_error(error):
        """Handle uploads exceeding MAX_CONTENT_LENGTH"""
        from flask import request, flash, redirect, url_for
        if request.path.startswith(app.config['ADMIN_URL_PREFIX'] + '/gallery/'):
            # Admin gallery forms: back to the page with a readable message
            # instead of a bare JSON error (the body was never parsed).
            limit_mb = (app.config.get('MAX_CONTENT_LENGTH') or 0) // (1024 * 1024)
            flash(f'That upload was too large: one upload can carry about {limit_mb} MB in total. '
                  'Upload fewer photos at a time, or use a YouTube link for long videos.', 'danger')
            target = url_for('admin.gallery_videos' if '/videos' in request.path else 'admin.gallery_photos')
            return redirect(target)
        if _wants_json():
            return {'error': 'File is too large'}, 413
        limit_mb = (app.config.get('MAX_CONTENT_LENGTH') or 0) // (1024 * 1024)
        return _error_page(413, 'File too large',
                            f'That upload was too large (limit: about {limit_mb} MB). Please try a smaller file.')

    @app.errorhandler(429)
    def rate_limit_error(error):
        """Handle requests exceeding a Flask-Limiter rate limit"""
        if _wants_json():
            return {'error': 'Too many requests. Please try again later.'}, 429
        return _error_page(429, 'Too many requests', 'Please slow down and try again in a minute.')

    # Context processors
    @app.context_processor
    def inject_church_info():
        """Inject church information into all templates"""
        from app.models import LiveStreamSetting, Devotion, Ebook, EbookCategory, Testimony
        try:
            live_stream = db.session.get(LiveStreamSetting, 1)
        except Exception:
            live_stream = None

        # Live counts for the blog sidebar's Categories widget, computed
        # once here instead of duplicated in every /blog/* route. Cached for
        # 60s: this runs on EVERY template render (admin pages included), so
        # uncached it was 4 extra COUNT queries per page view.
        blog_category_counts = cache.get('blog_category_counts')
        if blog_category_counts is None:
            try:
                blog_category_counts = {
                    'devotional': Devotion.query.count(),
                    'worship': Ebook.query.join(EbookCategory)
                                          .filter(EbookCategory.slug == 'worship').count(),
                    'leadership': Ebook.query.join(EbookCategory)
                                             .filter(EbookCategory.slug == 'leadership').count(),
                    'testimonies': Testimony.query.filter_by(status='approved').count(),
                }
                cache.set('blog_category_counts', blog_category_counts, timeout=60)
            except Exception:
                blog_category_counts = {'devotional': 0, 'worship': 0, 'leadership': 0, 'testimonies': 0}

        from app.security import site_base_url
        from app.site_settings import get_church_info
        from app.integrations import get_integration
        from datetime import datetime, timezone

        # Admin-editable site info (developer-only, /admin/site-settings),
        # cached and invalidated on save; falls back to the shipped defaults
        # if the site_settings table is empty or unreadable.
        church_info = get_church_info()

        return {
            'church_info': church_info,
            'site_settings': church_info,
            'live_stream': live_stream,
            'blog_category_counts': blog_category_counts,
            # Read at call time (dashboard > .env); see app/paystack_client.py.
            'paystack_public_key': get_integration('PAYSTACK_PUBLIC_KEY', ''),
            # Absolute public base URL (no trailing slash) from SITE_URL;
            # use instead of request.url_root (Host-header controlled).
            'site_url': site_base_url(),
            # Footer copyright year: server-rendered so it's correct even
            # with JS disabled; main.js's footerYear code re-sets the same
            # value client-side as a harmless no-op.
            'current_year': datetime.now(timezone.utc).year,
        }

    # Google Maps links built from Site settings' maps_query (one builder for
    # the contact map, "Get directions" buttons and footer links).
    from app.site_settings import maps_embed_url, maps_directions_url, maps_search_url
    app.add_template_global(maps_embed_url)
    app.add_template_global(maps_directions_url)
    app.add_template_global(maps_search_url)

    # Ministry "know more" page: renders detail_content with the same
    # lightweight writing convention as the newsletter composer (blank
    # line = paragraph, "- " = bullet, **bold**) -- see app/ministries.py.
    from app.ministries import render_detail_content
    app.add_template_global(render_detail_content)

    # WebP performance: lets a template add <source type="image/webp"> only
    # when a sibling .webp file actually exists on disk (pre-generated for
    # static images, or produced by a future admin upload) -- see
    # app/utils.py::static_webp_variant.
    from app.utils import static_webp_variant
    app.add_template_global(static_webp_variant)

    @app.template_global()
    def youtube_embed_url(url):
        """Turn a youtube.com/watch?v=... or youtu.be/... URL into an embeddable one."""
        # Only ever emits https://www.youtube.com/embed/<11-char id>; anything
        # that doesn't yield a well-formed video id renders nothing.
        import re
        from urllib.parse import urlparse, parse_qs
        if not url:
            return ''
        try:
            parsed = urlparse(url.strip())
        except ValueError:
            return ''
        host = (parsed.hostname or '').lower()
        if host not in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be', 'www.youtube-nocookie.com'):
            return ''
        video_id = ''
        if host == 'youtu.be':
            video_id = parsed.path.lstrip('/').split('/')[0]
        elif parse_qs(parsed.query).get('v'):
            video_id = parse_qs(parsed.query)['v'][0]
        else:
            parts = [p for p in parsed.path.split('/') if p]
            if len(parts) >= 2 and parts[0] in ('embed', 'live', 'shorts', 'v'):
                video_id = parts[1]
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id or ''):
            return ''
        return f'https://www.youtube.com/embed/{video_id}'

    @app.template_global()
    def facebook_embed_url(url):
        """Turn a facebook.com URL into Facebook's keyless video-plugin embed
        URL (https://www.facebook.com/plugins/video.php?href=...). No app
        ID, SDK script or API key needed: this is Facebook's public embed
        endpoint. Anything that isn't a facebook.com/fb.watch URL renders
        nothing."""
        from urllib.parse import urlparse, quote
        from app.utils import is_facebook_url
        if not url or not is_facebook_url(url):
            return ''
        parsed = urlparse(url.strip())
        # Re-serialize from the parsed, already-validated URL rather than
        # the raw input, so only a well-formed https://facebook.com/... URL
        # is ever embedded.
        safe_url = f'https://{parsed.netloc}{parsed.path}'
        if parsed.query:
            safe_url += f'?{parsed.query}'
        return f'https://www.facebook.com/plugins/video.php?href={quote(safe_url, safe="")}&show_text=false&autoplay=false'

    @app.url_defaults
    def _static_cache_bust(endpoint, values):
        """Append ?v=<mtime> to url_for('static', ...) URLs. Static files are
        cached for 30 days (SEND_FILE_MAX_AGE_DEFAULT), so without this a
        browser keeps running an old main.js after a deploy - e.g. the
        pre-fix contact form that never sent the phone number."""
        # JS/CSS only (the code that goes stale); image URLs, e.g. the
        # absolute logo URL in emails, stay unchanged.
        if (endpoint == 'static' and 'v' not in values
                and str(values.get('filename', '')).endswith(('.js', '.css'))):
            try:
                values['v'] = int(os.stat(os.path.join(app.static_folder, values['filename'])).st_mtime)
            except (OSError, TypeError, ValueError):
                pass

    # Health check endpoint
    @app.route('/health')
    def health_check():
        """Health check endpoint for monitoring"""
        return {'status': 'healthy', 'service': 'TAG Church Website'}, 200

    # Setup logging
    setup_logging(app)

    return app


def setup_logging(app):
    """Configure application logging"""
    if not app.debug and not app.testing:
        if not os.path.exists('logs'):
            os.mkdir('logs')
        
        # File handler
        file_handler = RotatingFileHandler('logs/tag_church.log', maxBytes=10240000, backupCount=10)
        file_handler.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
        ))
        file_handler.setLevel(logging.INFO)
        app.logger.addHandler(file_handler)
        app.logger.setLevel(logging.INFO)
        app.logger.info('TAG Church Website startup')
