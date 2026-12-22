"""
Maps: the contact-page embed, the "Get directions" links and the footer map
link are all built from Site settings' `maps_query` (app/site_settings.py
maps_*_url, Jinja globals). Keyless Google Maps URLs only, a plain-text
search (no invented coordinates), and the CSP must let the embed frame load.
"""
import html as html_lib
import re
from urllib.parse import parse_qs, urlparse

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app import site_settings as ss
from app.models import Admin

CUSTOM_QUERY = 'TAG Church & Annex, Dansoman #2, Accra'


@pytest.fixture
def maps_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'maps.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    app = create_app('testing')
    app.config['RATELIMIT_ENABLED'] = False
    with app.app_context():
        _db.create_all()
        cache.clear()
        yield app
        _db.session.remove()


def _attr(tag, name):
    m = re.search(rf'\s{name}="([^"]*)"', tag)
    return html_lib.unescape(m.group(1)) if m else None


def _iframe(page):
    m = re.search(r'<iframe\b[^>]*src="https://www\.google\.com/maps[^>]*>', page)
    assert m, 'Google Maps iframe missing from the contact page'
    return m.group(0)


def _directions_links(page):
    return [html_lib.unescape(h) for h in
            re.findall(r'href="(https://www\.google\.com/maps/dir/[^"]*)"', page)]


# ---- URL builders -----------------------------------------------------------

def test_embed_url_encodes_query():
    url = ss.maps_embed_url(CUSTOM_QUERY)
    parsed = urlparse(url)
    assert (parsed.scheme, parsed.netloc, parsed.path) == ('https', 'www.google.com', '/maps')
    qs = parse_qs(parsed.query)
    assert qs == {'q': [CUSTOM_QUERY], 'output': ['embed']}
    # Reserved characters are percent-encoded, never raw in the URL.
    assert '&' not in url.split('q=', 1)[1].split('&output', 1)[0]
    assert '%23' in url and '%26' in url and ' ' not in url
    assert 'key=' not in url


def test_directions_and_search_urls():
    d = urlparse(ss.maps_directions_url(CUSTOM_QUERY))
    assert (d.netloc, d.path) == ('www.google.com', '/maps/dir/')
    assert parse_qs(d.query) == {'api': ['1'], 'destination': [CUSTOM_QUERY]}
    s = urlparse(ss.maps_search_url(CUSTOM_QUERY))
    assert (s.netloc, s.path) == ('www.google.com', '/maps/search/')
    assert parse_qs(s.query) == {'api': ['1'], 'query': [CUSTOM_QUERY]}


def test_blank_query_falls_back_to_default_address():
    for fn in (ss.maps_embed_url, ss.maps_directions_url, ss.maps_search_url):
        assert fn('  ') == fn(None) == fn(ss.DEFAULTS['maps_query'])
    assert 'Dansoman' in ss.DEFAULTS['maps_query']
    # Text search only: no lat,lng pair is baked into any default link.
    assert not re.search(r'-?\d+\.\d+\s*(,|%2C)\s*-?\d+\.\d+', ss.maps_embed_url())


# ---- CSP --------------------------------------------------------------------

def test_csp_frame_src_allows_embed_host(maps_app):
    csp = maps_app.test_client().get('/contact').headers['Content-Security-Policy']
    frame_src = next(d for d in csp.split(';') if d.strip().startswith('frame-src')).split()[1:]
    assert ss.MAPS_EMBED_HOST in frame_src
    assert urlparse(ss.maps_embed_url()).netloc in frame_src


# ---- Rendered pages -----------------------------------------------------------

def test_contact_page_defaults_without_settings_rows(maps_app):
    page = maps_app.test_client().get('/contact').get_data(as_text=True)
    tag = _iframe(page)
    assert _attr(tag, 'src') == ss.maps_embed_url(ss.DEFAULTS['maps_query'])
    assert _attr(tag, 'title')
    assert _attr(tag, 'loading') == 'lazy'
    assert _attr(tag, 'referrerpolicy') == 'no-referrer-when-downgrade'
    assert re.search(r'\sallowfullscreen\b', tag)

    btn = re.search(r'<a\b[^>]*id="getDirectionsBtn"[^>]*>', page)
    assert btn, 'Get Directions must be a real link (works without JS)'
    btn = btn.group(0)
    assert _attr(btn, 'href') == ss.maps_directions_url(ss.DEFAULTS['maps_query'])
    assert _attr(btn, 'target') == '_blank'
    assert 'noopener' in _attr(btn, 'rel').split()


def test_all_directions_links_follow_settings(maps_app):
    with maps_app.app_context():
        dev = Admin(username='dev', email='dev@example.com', role='developer')
        dev.set_password('DevPass123!')
        _db.session.add(dev)
        _db.session.commit()
        ss.save_settings({'maps_query': CUSTOM_QUERY}, dev)
    client = maps_app.test_client()
    expected = ss.maps_directions_url(CUSTOM_QUERY)

    contact = client.get('/contact').get_data(as_text=True)
    assert _attr(_iframe(contact), 'src') == ss.maps_embed_url(CUSTOM_QUERY)
    home = client.get('/').get_data(as_text=True)
    for page in (contact, home):
        links = _directions_links(page)
        assert links and set(links) == {expected}
        assert ss.maps_search_url(CUSTOM_QUERY) in html_lib.unescape(page)  # footer map link
        assert 'maps.google.com' not in page
    for a in re.findall(r'<a\b[^>]*href="https://www\.google\.com/maps[^>]*>', contact + home):
        assert _attr(a, 'target') == '_blank' and 'noopener' in _attr(a, 'rel').split()
