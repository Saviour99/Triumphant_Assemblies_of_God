"""
Live stream: a singleton LiveStreamSetting row picks a platform per
broadcast ('youtube'|'facebook') and the matching URL column. The public
homepage #livestream section only renders when is_live is true and the
chosen platform's URL is set, with a small "Live on <Platform>" badge next
to whichever embed (YouTube iframe or Facebook's keyless video-plugin
iframe) matches.

Uses the same throwaway-sqlite-app pattern as tests/test_maps.py (own
fixture, CSRF disabled only here) rather than the real test MySQL DB, so
rendering the homepage needs no fixtures beyond a single settings row.
"""
import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import LiveStreamSetting
from app.utils import is_facebook_url, is_youtube_url


@pytest.fixture
def ls_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                         f"sqlite:///{tmp_path / 'live_stream.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    app = create_app('testing')
    app.config['RATELIMIT_ENABLED'] = False
    with app.app_context():
        _db.create_all()
        cache.clear()
        yield app
        _db.session.remove()


def _set_live(platform, url):
    setting = LiveStreamSetting(id=1, is_live=True, platform=platform,
                                 youtube_url=url if platform == 'youtube' else None,
                                 facebook_url=url if platform == 'facebook' else None)
    _db.session.add(setting)
    _db.session.commit()


# ---- URL validators ----------------------------------------------------

def test_is_facebook_url_accepts_facebook_domains():
    assert is_facebook_url('https://www.facebook.com/TAGChurch/videos/12345')
    assert is_facebook_url('https://facebook.com/watch/?v=12345')


def test_is_facebook_url_rejects_non_facebook():
    assert not is_facebook_url('https://www.youtube.com/watch?v=abc')
    assert not is_facebook_url('https://evil.example.com/facebook.com')
    assert not is_facebook_url('')


def test_is_youtube_url_rejects_facebook():
    assert not is_youtube_url('https://www.facebook.com/TAGChurch/videos/12345')


# ---- Public homepage: YouTube -------------------------------------------

def test_homepage_renders_youtube_live_stream(ls_app):
    with ls_app.app_context():
        _set_live('youtube', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    client = ls_app.test_client()
    resp = client.get('/')
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert 'id="livestream"' in page
    assert 'Live on YouTube' in page
    assert 'https://www.youtube.com/embed/dQw4w9WgXcQ' in page
    assert 'facebook.com/plugins/video.php' not in page


# ---- Public homepage: Facebook -------------------------------------------

def test_homepage_renders_facebook_live_stream(ls_app):
    with ls_app.app_context():
        _set_live('facebook', 'https://www.facebook.com/TAGChurch/videos/999')
    client = ls_app.test_client()
    resp = client.get('/')
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert 'id="livestream"' in page
    assert 'Live on Facebook' in page
    assert 'facebook.com/plugins/video.php' in page
    assert 'href=https%3A%2F%2Fwww.facebook.com%2FTAGChurch%2Fvideos%2F999' in page


# ---- Not live / missing URL -----------------------------------------------

def test_homepage_hides_section_when_not_live(ls_app):
    with ls_app.app_context():
        setting = LiveStreamSetting(id=1, is_live=False, platform='youtube',
                                     youtube_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        _db.session.add(setting)
        _db.session.commit()
    client = ls_app.test_client()
    resp = client.get('/')
    assert resp.status_code == 200
    assert 'id="livestream"' not in resp.get_data(as_text=True)
