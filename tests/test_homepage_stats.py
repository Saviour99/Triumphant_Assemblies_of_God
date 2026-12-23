"""
Homepage "Church in numbers" stats band (CLAUDE.md Part C):
- app/utils.py::round_member_stat / round_down_nearest unit tests.
- Rendered homepage with a few different seeded member counts, confirming
  the displayed stat matches the rule exactly (throwaway SQLite, same
  pattern as tests/test_executives.py).
"""
import json

import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Member, Ministry, SiteSetting
from app.utils import round_member_stat, round_down_nearest


# ============ round_member_stat ============

@pytest.mark.parametrize('count,expected', [
    (0, 0),
    (1, 1),    # under 100: the owner's rule is to show the real count as-is,
    (99, 99),  # not round a small real number down to a misleading "0"
    (100, 100),
    (244, 200),
    (803, 800),
    (999, 900),        # boundary just under 1000: nearest-100 branch
    (1000, 1000),      # boundary at 1000: switches to nearest-1000 branch
    (1999, 1000),      # boundary just under 2000
    (2000, 2000),      # boundary at 2000
    (2999, 2000),
    (10500, 10000),
])
def test_round_member_stat(count, expected):
    assert round_member_stat(count) == expected


# ============ round_down_nearest ============

@pytest.mark.parametrize('n,step,expected', [
    (0, 10, 0),
    (5, 10, 0),
    (9, 10, 0),
    (10, 10, 10),       # boundary
    (32, 10, 30),
    (29, 10, 20),
    (99, 10, 90),
    (100, 10, 100),
])
def test_round_down_nearest(n, step, expected):
    assert round_down_nearest(n, step) == expected


def test_round_down_nearest_rejects_nonpositive():
    assert round_down_nearest(-5, 10) == 0
    assert round_down_nearest(5, 0) == 0


# ============ Homepage render ============

def _make_app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'stats.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    app = create_app('testing')
    app.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    app.config['RATELIMIT_ENABLED'] = False
    app.config['MEDIA_COMPRESS_ENABLED'] = False
    return app


def _seed_members(n):
    # A fixed dummy hash, not set_password(): hashing a real password per
    # row is expensive (intentionally, for login security) and these rows
    # are only ever counted, never authenticated as, in this test.
    for i in range(n):
        member = Member(full_name=f'Test Member {i}', email=f'member{i}@church.example.org',
                        password_hash='not-a-real-hash')
        _db.session.add(member)
    _db.session.commit()


@pytest.mark.parametrize('member_count,expected_display,expected_counter,expect_plus', [
    (0, '0', '0', False),        # under 100: exact count, no "+"
    (3, '3', '3', False),
    (99, '99', '99', False),
    (100, '100', '100', True),   # 100+: now in the rounded-floor regime
    (244, '200', '200', True),
    (999, '900', '900', True),
    (1000, '1,000', '1000', True),   # exactly 1000 still reads "1,000+" —
    (2500, '2,000', '2000', True),   # it's still a rounded floor, not a precise count
])
def test_homepage_members_stat(tmp_path, monkeypatch, member_count, expected_display, expected_counter, expect_plus):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        _seed_members(member_count)
        page = app.test_client().get('/').data.decode()
        suffix = '+' if expect_plus else ''
        assert f'data-counter="{expected_counter}">{expected_display}</span>{suffix}' in page
        if not expect_plus:
            assert f'data-counter="{expected_counter}">{expected_display}</span>+' not in page
        _db.session.remove()


def test_homepage_years_of_service_rounds_down_from_founded_year(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        from datetime import datetime
        founded = datetime.now().year - 32  # -> 32 years of service -> rounds down to 30
        _db.session.add(SiteSetting(setting_key='founded_year', setting_value=json.dumps(str(founded))))
        _db.session.commit()
        page = app.test_client().get('/').data.decode()
        assert 'data-counter="30">30</span>+' in page
        _db.session.remove()


def test_homepage_years_of_service_under_ten_shows_exact(tmp_path, monkeypatch):
    """A church under 10 years old shows the real number, not "0+"."""
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        from datetime import datetime
        founded = datetime.now().year - 4
        _db.session.add(SiteSetting(setting_key='founded_year', setting_value=json.dumps(str(founded))))
        _db.session.commit()
        page = app.test_client().get('/').data.decode()
        assert 'data-counter="4">4</span>' in page
        assert 'data-counter="4">4</span>+' not in page
        _db.session.remove()


def test_homepage_active_ministries_is_live_published_count(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        for i in range(3):
            _db.session.add(Ministry(name=f'Test Ministry {i}', slug=f'test-ministry-{i}',
                                     short_description='Desc', is_published=True))
        _db.session.add(Ministry(name='Test Hidden', slug='test-hidden',
                                 short_description='Desc', is_published=False))
        _db.session.commit()
        page = app.test_client().get('/').data.decode()
        assert 'data-counter="3">3</span>' in page
        _db.session.remove()


def test_homepage_souls_won_is_manual_site_setting(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        _db.session.add(SiteSetting(setting_key='souls_won', setting_value=json.dumps('6,200+')))
        _db.session.commit()
        page = app.test_client().get('/').data.decode()
        assert '6,200+' in page
        _db.session.remove()


def test_homepage_souls_won_defaults_when_unset(tmp_path, monkeypatch):
    app = _make_app(tmp_path, monkeypatch)
    with app.app_context():
        _db.create_all()
        cache.clear()
        page = app.test_client().get('/').data.decode()
        assert '5,000+' in page
        _db.session.remove()
