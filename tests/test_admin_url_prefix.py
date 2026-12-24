"""
The rest of the suite always runs against TestingConfig's pinned
ADMIN_URL_PREFIX = '/admin', so it would never catch a regression in the
dynamic-prefix wiring itself (app/__init__.py registering admin_bp with
app.config['ADMIN_URL_PREFIX'], rather than a hardcoded path). This file
builds an app with a non-default prefix and checks the wiring directly.
"""
import config as config_module
from app import create_app, db as _db


def _make_app(prefix):
    original = config_module.TestingConfig.ADMIN_URL_PREFIX
    config_module.TestingConfig.ADMIN_URL_PREFIX = prefix
    try:
        application = create_app('testing')
    finally:
        config_module.TestingConfig.ADMIN_URL_PREFIX = original
    return application


def test_admin_routes_resolve_under_custom_prefix():
    app = _make_app('/secret-area')
    with app.app_context():
        _db.create_all()
        try:
            assert app.url_map.bind('localhost').match('/secret-area/login', method='GET') == \
                ('admin.login', {})
        finally:
            _db.session.remove()
            _db.drop_all()


def test_admin_routes_do_not_resolve_under_default_prefix_when_customized():
    app = _make_app('/secret-area')
    client = app.test_client()
    with app.app_context():
        _db.create_all()
        try:
            resp = client.get('/admin/login')
            assert resp.status_code == 404
            resp = client.get('/secret-area/login')
            assert resp.status_code == 200
        finally:
            _db.session.remove()
            _db.drop_all()


def test_robots_txt_disallows_the_custom_admin_prefix():
    app = _make_app('/secret-area')
    client = app.test_client()
    with app.app_context():
        _db.create_all()
        try:
            resp = client.get('/robots.txt')
            assert b'Disallow: /secret-area/' in resp.data
            assert b'Disallow: /admin/' not in resp.data
        finally:
            _db.session.remove()
            _db.drop_all()
