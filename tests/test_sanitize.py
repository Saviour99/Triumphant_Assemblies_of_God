"""
app.utils.sanitize_text: input hygiene that keeps ordinary punctuation.

SQL safety comes from the ORM's bound parameters and HTML safety from Jinja2
autoescaping, so the sanitizer must not eat apostrophes, quotes, brackets,
& ; % + or non-ASCII letters. Self-contained: throwaway SQLite file in
pytest's tmp_path (not the MySQL test DB).
"""
import pytest

import config as config_module
from app import create_app, db as _db, cache
from app.models import Admin, Member, Testimony as TestimonyRow, PrayerRequest, ContactMessage
from app.utils import sanitize_text, sanitize_multiline_text


# ---------------------------------------------------------------- unit

@pytest.mark.parametrize('text', [
    "I'm grateful (Psalm 23)",
    'He said "Amen" & we said "Amen" too; 100% + more',
    'Kwame Nkrumah-Ofori, 50% of 2+2 = 4',
    'I <3 Jesus and 1 < 2 > 0',
    'Praise God \U0001F64F\U0001F525',
])
def test_punctuation_and_emoji_preserved(text):
    assert sanitize_text(text) == text
    assert sanitize_text(text, single_line=True) == text


def test_twi_and_ghanaian_names_preserved():
    text = 'Ɛ ɛ ɔ Ɔ Nyame adɔ — Ama Aseɛ, Kofi Adɔm'
    assert sanitize_text(text) == text


def test_html_tags_removed_text_kept():
    assert sanitize_text('<script>alert(1)</script>Hi') == 'alert(1)Hi'
    assert sanitize_text('<b>Amen</b> <a href="x" onclick="y">link</a>') == 'Amen link'
    assert sanitize_text('before<!-- hidden <b> -->after') == 'beforeafter'
    assert '<' not in sanitize_text('<img src=x onerror=alert(1)>')


def test_control_chars_removed_newlines_and_tabs_kept():
    raw = 'a\x00b\x07c\x1bd\x7fe\tf\r\ng\rh\x0bi\x0cj'
    assert sanitize_text(raw) == 'abcde\tf\ng\nhij'


def test_blank_lines_collapsed_and_trimmed():
    raw = '  \n\nPara one.   \n\n\n\n\nPara two.\n   \n   \n  \n'
    assert sanitize_text(raw) == 'Para one.\n\nPara two.'
    assert sanitize_text('a\n\nb') == 'a\n\nb'


def test_single_line_collapses_whitespace():
    assert sanitize_text('  Ama \n\t Mensah\r\n ', single_line=True) == 'Ama Mensah'


def test_max_length():
    assert sanitize_text('abcdef', max_length=3) == 'abc'
    assert sanitize_text('ab   cd', single_line=True, max_length=3) == 'ab'


def test_none_empty_and_non_str():
    assert sanitize_text(None) == ''
    assert sanitize_text('') == ''
    assert sanitize_text('   ') == ''
    assert sanitize_text(42) == '42'


def test_multiline_keeps_punctuation_drops_blank_lines():
    raw = "Pray for (our) leaders\r\n\r\n  Don't fear; 100% trust  \n<b>Give</b> & receive"
    assert sanitize_multiline_text(raw) == "Pray for (our) leaders\nDon't fear; 100% trust\nGive & receive"


# ---------------------------------------------------------------- app

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'sanitize.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', False)
    monkeypatch.setattr(config_module.TestingConfig, 'RATELIMIT_ENABLED', False, raising=False)
    application = create_app('testing')
    application.config['UPLOAD_FOLDER'] = str(tmp_path / 'uploads')
    application.config['RATELIMIT_ENABLED'] = False
    with application.app_context():
        _db.create_all()
        cache.clear()
        admin = Admin(username='pastor', email='pastor@church.example.org', role='pastor')
        admin.set_password('Secret123!')
        member = Member(full_name="Ama O'Neil-Aseɛ", email='ama@example.com')
        member.set_password('MemberPass123!')
        _db.session.add_all([admin, member])
        _db.session.commit()
        yield application
        _db.session.remove()


def _login(c, url, email, password):
    r = c.post(url, data={'email': email, 'password': password})
    assert r.status_code == 302


TESTIMONY = ("I'm grateful (Psalm 23) -- God gave us 100% + more & \"peace\"; "
             "Nyame adɔ ɛyɛ. <script>alert(1)</script>Amen")


def test_testimony_round_trip_escaped_on_public_page(app):
    member = app.test_client()
    _login(member, '/members/login', 'ama@example.com', 'MemberPass123!')
    r = member.post('/blog/testimonies/share', data={'testimony': TESTIMONY, 'consent': 'y'},
                    content_type='multipart/form-data')
    assert r.status_code == 302

    t = TestimonyRow.query.one()
    assert t.testimony.startswith("I'm grateful (Psalm 23) -- God gave us 100% + more & \"peace\"; ")
    assert 'Nyame adɔ ɛyɛ.' in t.testimony
    assert t.testimony.endswith('alert(1)Amen') and '<script>' not in t.testimony
    assert t.name == "Ama O'Neil-Aseɛ"

    admin = app.test_client()
    _login(admin, '/admin/login', 'pastor@church.example.org', 'Secret123!')
    assert admin.post(f'/admin/testimonies/{t.id}/approve').status_code == 302
    cache.clear()

    html = app.test_client().get('/blog/testimonies').get_data(as_text=True)
    # Autoescaped on output: the apostrophe/quotes/& arrive as entities and
    # display as the original characters; no live markup.
    assert 'I&#39;m grateful (Psalm 23)' in html
    assert '100% + more &amp; &#34;peace&#34;;' in html
    assert 'Nyame adɔ ɛyɛ.' in html
    assert 'alert(1)Amen' in html
    assert 'O&#39;Neil-Aseɛ' in html


def test_injected_markup_in_stored_value_is_escaped_on_render(app):
    # Even a value that bypassed sanitize_text (legacy row, direct DB write)
    # is escaped by Jinja autoescaping when rendered.
    _db.session.add(TestimonyRow(name='<b>X</b>', testimony='<script>alert(1)</script>Hi there friends',
                              status='approved'))
    _db.session.commit()
    cache.clear()
    html = app.test_client().get('/blog/testimonies').get_data(as_text=True)
    assert '<script>alert(1)</script>Hi' not in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;Hi' in html
    assert '&lt;b&gt;X&lt;/b&gt;' in html


def test_prayer_request_api_keeps_punctuation(app, monkeypatch):
    monkeypatch.setattr('app.routes.validate_email', lambda e: True)
    r = app.test_client().post('/api/prayer-request', json={
        'name': "Kofi  O'Brien\n(Deacon)",
        'email': 'kofi+prayer@example.com',
        'topic': 'Health & healing',
        'message': "Please pray: I'm 50% recovered (thank God); \"keep going\"\r\n\r\n\r\n\r\nAmen ɛ",
    })
    assert r.status_code == 201
    p = PrayerRequest.query.one()
    assert p.name == "Kofi O'Brien (Deacon)"
    assert p.email == 'kofi+prayer@example.com'
    assert p.topic == 'Health & healing'
    assert p.message == "Please pray: I'm 50% recovered (thank God); \"keep going\"\n\nAmen ɛ"


def test_contact_api_keeps_plus_in_phone(app, monkeypatch):
    monkeypatch.setattr('app.routes.validate_email', lambda e: True)
    monkeypatch.setattr('app.routes.notify_church', lambda *a, **k: None)
    r = app.test_client().post('/api/contact-form', json={
        'name': 'Yaw', 'email': 'yaw@example.com', 'phone': '+233 (50) 111-6130',
        'subject': "Pastor's visit", 'message': 'Can we meet?',
    })
    assert r.status_code == 201
    m = ContactMessage.query.one()
    assert m.phone == '+233501116130'  # normalised to E.164 on save
    assert m.subject == "Pastor's visit"
