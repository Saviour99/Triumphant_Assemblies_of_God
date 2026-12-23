"""
Newsletter (Resend Broadcasts) tests. Self-contained: they run against a
throwaway SQLite file in pytest's tmp_path, and every HTTP call to Resend
is mocked at app.resend_client.requests.request — nothing touches the
network.
"""
import io
import json as _json
import re
from datetime import timedelta
from unittest import mock

import pytest

import config as config_module
from app import create_app, db as _db
from app import newsletter_resend as provider
from app import resend_client
from app.models import Admin, NewsletterCampaign, NewsletterSubscriber
from app.newsletter_render import format_body, is_http_url, render_email

NL_KEYS = ('RESEND_API_KEY', 'RESEND_AUDIENCE_ID', 'MAIL_FROM', 'MAIL_REPLY_TO', 'SITE_URL')
NL_ENV = {
    'RESEND_API_KEY': 're_test_123',
    'RESEND_AUDIENCE_ID': 'seg_1',
    'MAIL_FROM': 'Triumphant AG <news@church.example.org>',
    'SITE_URL': 'https://church.example.org',
}


@pytest.fixture
def nl_app(tmp_path, monkeypatch):
    # The real .env may hold values; tests must not see them.
    for k in NL_KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'nl.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    monkeypatch.setattr(provider, 'SYNC_PAUSE', 0)
    monkeypatch.setattr(resend_client, 'RETRY_DELAY', 0)
    app = create_app('testing')
    app.config['RATELIMIT_ENABLED'] = False
    for k in NL_KEYS:
        app.config[k] = ''
    with app.app_context():
        _db.create_all()
        admin = Admin(username='pastor', email='pastor@church.example.org', role='pastor')
        admin.set_password('Secret123!')
        _db.session.add(admin)
        _db.session.add_all([NewsletterSubscriber(email='a@example.com'),
                             NewsletterSubscriber(email='b@example.com'),
                             NewsletterSubscriber(email='c@example.com'),
                             NewsletterSubscriber(email='d@example.com')])
        _db.session.commit()
        yield app
        _db.session.remove()


@pytest.fixture
def admin_client(nl_app):
    c = nl_app.test_client()
    r = c.post('/admin/login', data={'email': 'pastor@church.example.org', 'password': 'Secret123!'})
    assert r.status_code == 302
    return c


def _resp(status=200, body=None):
    r = mock.Mock()
    r.status_code = status
    r.reason = 'reason'
    r.content = b'' if body is None else _json.dumps(body).encode()
    if body is None:
        r.json.side_effect = ValueError
    else:
        r.json.return_value = body
    return r


class FakeResend:
    """Minimal in-memory Resend: contacts (global, with `unsubscribed`),
    one segment, broadcasts and emails. Records every call."""

    def __init__(self, contacts=None, segment=()):
        self.contacts = dict(contacts or {})   # email -> {'unsubscribed': bool}
        self.segment = set(segment)
        self.broadcasts = {}
        self.calls = []
        self.emails = []
        self.fail = {}                         # (method, path-prefix) -> (status, body)

    def __call__(self, method, url, json=None, headers=None, timeout=None):
        path = url.replace('https://api.resend.com', '')
        self.calls.append((method, path, json, dict(headers or {})))
        assert headers['Authorization'] == 'Bearer re_test_123'
        assert timeout
        for (m, prefix), (status, body) in self.fail.items():
            if m == method and path.startswith(prefix):
                return _resp(status, body)
        base = path.split('?')[0]
        if method == 'GET' and base == '/contacts':
            data = [{'id': f'id-{e}', 'email': e, 'unsubscribed': self.contacts[e]['unsubscribed']}
                    for e in sorted(self.segment)]
            return _resp(200, {'object': 'list', 'has_more': False, 'data': data})
        m = re.fullmatch(r'/contacts/([^/]+)', base)
        if method == 'GET' and m:
            email = m.group(1)
            if email not in self.contacts:
                return _resp(404, {'statusCode': 404, 'name': 'not_found', 'message': 'Contact not found'})
            return _resp(200, {'object': 'contact', 'email': email, **self.contacts[email]})
        if method == 'POST' and base == '/contacts':
            assert json['email'] not in self.contacts, 'must never re-create an existing contact'
            self.contacts[json['email']] = {'unsubscribed': json['unsubscribed']}
            if any(s['id'] == 'seg_1' for s in json.get('segments', [])):
                self.segment.add(json['email'])
            return _resp(200, {'object': 'contact', 'id': 'new'})
        m = re.fullmatch(r'/contacts/([^/]+)/segments/seg_1', base)
        if method == 'POST' and m:
            self.segment.add(m.group(1))
            return _resp(200, {'id': 'seg_1'})
        if method == 'POST' and base == '/broadcasts':
            bid = f'b{len(self.broadcasts) + 1}'
            self.broadcasts[bid] = dict(json, status='draft')
            return _resp(200, {'object': 'broadcast', 'id': bid})
        m = re.fullmatch(r'/broadcasts/([^/]+)', base)
        if m and method == 'PATCH':
            self.broadcasts[m.group(1)].update(json)
            return _resp(200, {'object': 'broadcast', 'id': m.group(1)})
        if m and method == 'GET':
            return _resp(200, dict(self.broadcasts[m.group(1)], id=m.group(1)))
        if m and method == 'DELETE':
            self.broadcasts.pop(m.group(1), None)
            return _resp(200, {'object': 'broadcast', 'id': m.group(1), 'deleted': True})
        m = re.fullmatch(r'/broadcasts/([^/]+)/send', base)
        if m and method == 'POST':
            assert headers.get('Idempotency-Key') == f'newsletter-send-{m.group(1)}'
            self.broadcasts[m.group(1)]['status'] = 'queued'
            return _resp(200, {'id': m.group(1)})
        if method == 'POST' and base == '/emails':
            self.emails.append(json)
            return _resp(200, {'id': 'email-1'})
        raise AssertionError(f'unexpected call {method} {path}')

    def sends(self):
        return [c for c in self.calls if c[1].endswith('/send')]


def _patch(fake):
    return mock.patch('app.resend_client.requests.request', side_effect=fake)


# ============ app/newsletter_resend.py ============

def test_missing_keys_and_configured(nl_app):
    assert provider.missing_keys() == list(provider.REQUIRED_KEYS)
    assert not provider.is_configured()
    nl_app.config.update(NL_ENV)
    assert provider.missing_keys() == [] and provider.is_configured()


def test_not_configured_raises_without_http(nl_app):
    with mock.patch('app.resend_client.requests.request') as req:
        with pytest.raises(provider.NewsletterError):
            provider.send_broadcast('b1')
        req.assert_not_called()


def test_sync_never_resubscribes_or_recreates(nl_app):
    nl_app.config.update(NL_ENV)
    fake = FakeResend(
        contacts={'a@example.com': {'unsubscribed': False},     # already in segment
                  'b@example.com': {'unsubscribed': True},      # opted out, not in segment
                  'c@example.com': {'unsubscribed': False}},    # exists, not in segment
        segment={'a@example.com'})
    with _patch(fake):
        totals = provider.sync_contacts(['a@example.com', 'B@example.com', 'c@example.com',
                                         'd@example.com', 'd@example.com', ''])
    assert totals == {'new': 1, 'added': 1, 'skipped_unsubscribed': 1, 'errors': 0}
    assert fake.contacts['b@example.com']['unsubscribed'] is True       # still opted out
    assert 'b@example.com' not in fake.segment
    assert fake.segment == {'a@example.com', 'c@example.com', 'd@example.com'}
    assert fake.contacts['d@example.com'] == {'unsubscribed': False}
    # 'a' (already in segment) was never looked up or touched
    assert not any('a@example.com' in c[1] for c in fake.calls if c[0] != 'GET' or '/contacts/' in c[1])


def test_sync_counts_single_address_errors(nl_app):
    nl_app.config.update(NL_ENV)
    fake = FakeResend()
    fake.fail[('POST', '/contacts')] = (422, {'name': 'validation_error', 'message': 'Invalid email'})
    with _patch(fake):
        totals = provider.sync_contacts(['x@example.com'])
    assert totals['errors'] == 1


def test_error_message_is_surfaced(nl_app):
    nl_app.config.update(NL_ENV)
    fake = FakeResend()
    fake.fail[('POST', '/broadcasts')] = (403, {'name': 'validation_error',
                                               'message': 'The church.example.org domain is not verified.'})
    with _patch(fake):
        with pytest.raises(provider.NewsletterError) as exc:
            provider.create_broadcast('S', '<p>x</p>', 'r@x.org', 'n')
    assert 'domain is not verified' in exc.value.detail and '403' in exc.value.detail


def test_network_error(nl_app):
    import requests
    nl_app.config.update(NL_ENV)
    with mock.patch('app.resend_client.requests.request', side_effect=requests.ConnectionError):
        with pytest.raises(provider.NewsletterError, match='reach Resend'):
            provider.get_broadcast('b1')


def test_reply_to(nl_app):
    assert provider.reply_to_for('p@church.org') == 'p@church.org'
    nl_app.config['MAIL_REPLY_TO'] = 'office@church.org'
    assert provider.reply_to_for('') == 'office@church.org'


# ============ rendering ============

def test_format_body_escapes_and_formats(nl_app):
    with nl_app.test_request_context():
        html = str(format_body(
            'Hello <script>alert(1)</script> **friends**\n\n- one\n- two https://x.org/a?b=1&c=2.\n\n'
            'Bad javascript:alert(1) "quote"'))
    assert '<script>' not in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html
    assert '<strong>friends</strong>' in html
    assert html.count('<li ') == 2
    assert 'href="https://x.org/a?b=1&amp;c=2"' in html  # trailing "." not in link
    assert 'href="javascript' not in html
    assert '&#34;quote&#34;' in html


def test_is_http_url():
    assert is_http_url('https://example.org/x')
    assert not is_http_url('javascript:alert(1)')
    assert not is_http_url('https://')
    assert not is_http_url('ftp://example.org')


def test_email_template_modes_and_absolute_logo(nl_app):
    nl_app.config.update(NL_ENV)
    with nl_app.test_request_context():
        html = render_email('Sub <b>', 'Body', preview_text='Pre <i>', cta_label='Go',
                            cta_url='https://x.org', mode='broadcast')
        test = render_email('Sub', 'Body', mode='test')
        prev = render_email('Sub', 'Body', mode='preview')
        bad = render_email('Sub', 'Body', cta_label='Go', cta_url='javascript:alert(1)', mode='broadcast')
    assert 'href="{{{RESEND_UNSUBSCRIBE_URL}}}"' in html
    assert '*|' not in html  # no Mailchimp merge tags left
    assert 'src="https://church.example.org/static/img/logo2.png"' in html
    assert 'Sub &lt;b&gt;' in html and 'Sub <b>' not in html
    assert 'Pre &lt;i&gt;' in html
    assert 'GPFH+9MW, Gbebu Rd, Accra, Ghana' in html
    assert 'v:roundrect' in html and 'href="https://x.org"' in html
    assert 'RESEND_UNSUBSCRIBE_URL' not in test and 'href="https://church.example.org"' in test
    assert 'RESEND_UNSUBSCRIBE_URL' not in prev
    assert 'javascript:' not in bad


def test_linkify_cannot_inject_attributes_or_schemes(nl_app):
    cases = [
        'https://x.org/"onmouseover="alert(1)',
        "https://x.org/a'onclick='alert(1)",
        'https://x.org/`x` https://x.org/<img src=x onerror=alert(1)>',
        'javascript:alert(1) JaVaScRiPt:alert(2) data:text/html;base64,PHNjcmlwdD4=',
        'vbscript:msgbox(1) <a href="javascript:alert(3)">x</a>',
        '**<img src=x onerror=alert(4)>** and **"bold"**',
        'https://x.org/?q=&quot;&lt;',
    ]
    with nl_app.test_request_context():
        out = [str(format_body(c)) for c in cases]
    joined = '\n'.join(out)
    assert '<img' not in joined and '<script' not in joined
    assert 'href="javascript' not in joined.lower()
    assert 'href="data:' not in joined and 'href="vbscript' not in joined
    assert 'onmouseover="' not in joined and "onclick='" not in joined
    for href in re.findall(r'href="([^"]*)"', joined):
        assert href.startswith(('https://', 'http://'))
        assert not set('<>"\'`') & set(href)
    assert 'href="https://x.org/"' in out[0] and '&#34;onmouseover=&#34;alert(1)' in out[0]
    assert '<strong>&lt;img src=x onerror=alert(4)&gt;</strong>' in out[5]
    assert '<strong>&#34;bold&#34;</strong>' in out[5]
    assert 'href="https://x.org/?q=&amp;quot;&amp;lt"' in out[6]  # trailing ";" is punctuation


# ============ admin routes ============

def test_landing_and_compose_render_not_connected(admin_client):
    r = admin_client.get('/admin/newsletter-subscribers')
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    assert "Resend isn't connected yet" in page
    for key in ('RESEND_API_KEY', 'RESEND_AUDIENCE_ID', 'MAIL_FROM', 'SITE_URL'):
        assert key in page
    assert 'Mailchimp' not in page and 'MAILCHIMP' not in page
    assert 'Ask them' in page  # pastor isn't the developer: no Integrations link
    assert 'Write a newsletter' in page
    r = admin_client.get('/admin/newsletter/compose')
    body = r.get_data(as_text=True)
    assert r.status_code == 200 and 'previewFrame' in body
    # sidebar Newsletter link is active on the compose page
    assert re.search(r'class="nav-link active"[^>]*newsletter-subscribers', body)


def test_preview_escapes_script(admin_client):
    r = admin_client.post('/admin/newsletter/preview', data={
        'subject': '<script>alert("s")</script>', 'body_text': 'Hi <script>alert(1)</script>'})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert '<script>' not in html
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in html


def test_save_draft_validates_cta(admin_client, nl_app):
    r = admin_client.post('/admin/newsletter/compose', data={
        'action': 'save', 'subject': 'Hi', 'body_text': 'Body',
        'cta_label': 'Go', 'cta_url': 'javascript:alert(1)'})
    assert r.status_code == 200 and 'http:// or https://' in r.get_data(as_text=True)
    r = admin_client.post('/admin/newsletter/compose', data={
        'action': 'save', 'subject': 'Hi', 'body_text': 'Body', 'cta_label': 'Go',
        'cta_url': 'https://x.org'})
    assert r.status_code == 302
    c = NewsletterCampaign.query.one()
    assert c.status == 'draft' and c.author_admin_id is not None and c.provider == 'resend'
    r = admin_client.get(f'/admin/newsletter/{c.id}')
    assert r.status_code == 200
    assert 'disabled' in r.get_data(as_text=True)  # send buttons off without Resend


def _draft(**kw):
    c = NewsletterCampaign(subject='Sunday', body_text='Come!', status=kw.pop('status', 'draft'), **kw)
    _db.session.add(c)
    _db.session.commit()
    return c.id


def _reload(cid):
    c = _db.session.get(NewsletterCampaign, cid)
    _db.session.refresh(c)
    return c


def test_test_send_goes_only_to_admin(admin_client, nl_app):
    nl_app.config.update(NL_ENV)
    cid = _draft()
    fake = FakeResend()
    with _patch(fake):
        r = admin_client.post(f'/admin/newsletter/{cid}/test')
    assert r.status_code == 302
    assert len(fake.emails) == 1 and not fake.broadcasts
    email = fake.emails[0]
    assert email['to'] == ['pastor@church.example.org']
    assert email['subject'] == '[Test] Sunday'
    assert email['from'] == NL_ENV['MAIL_FROM'] and email['reply_to'] == 'pastor@church.example.org'
    assert 'RESEND_UNSUBSCRIBE_URL' not in email['html']


def test_send_flow_and_no_double_send(admin_client, nl_app):
    nl_app.config.update(NL_ENV)
    cid = _draft()
    fake = FakeResend()

    # Without the confirmation tick nothing happens.
    with _patch(fake):
        r = admin_client.post(f'/admin/newsletter/{cid}/send', data={})
    assert r.status_code == 302 and not fake.calls

    with _patch(fake):
        r = admin_client.post(f'/admin/newsletter/{cid}/send', data={'confirm': 'yes'})
        r2 = admin_client.post(f'/admin/newsletter/{cid}/send', data={'confirm': 'yes'})
    assert r.status_code == 302 and r2.status_code == 302
    assert len(fake.sends()) == 1
    assert fake.segment == {'a@example.com', 'b@example.com', 'c@example.com', 'd@example.com'}
    (bid, b), = fake.broadcasts.items()
    assert b['segment_id'] == 'seg_1' and b['from'] == NL_ENV['MAIL_FROM']
    assert b['reply_to'] == 'pastor@church.example.org' and b['subject'] == 'Sunday'
    assert '{{{RESEND_UNSUBSCRIBE_URL}}}' in b['html']
    c = _reload(cid)
    assert c.status == 'sent' and c.provider_message_id == bid and c.recipient_count == 4
    assert c.provider == 'resend' and c.sent_at is not None


def test_retry_after_failure_reuses_broadcast_and_detects_already_sent(admin_client, nl_app):
    nl_app.config.update(NL_ENV)
    cid = _draft()
    fake = FakeResend()
    fake.fail[('POST', '/broadcasts/b1/send')] = (500, {'name': 'application_error', 'message': 'Boom'})
    with _patch(fake):
        r = admin_client.post(f'/admin/newsletter/{cid}/send', data={'confirm': 'yes'},
                              follow_redirects=True)
    assert 'Resend said: Boom' in r.get_data(as_text=True)
    c = _reload(cid)
    assert c.status == 'failed' and c.provider_message_id == 'b1' and 'Boom' in c.error

    # Resend actually queued it despite the error: the retry must not resend.
    fake.fail.clear()
    fake.broadcasts['b1']['status'] = 'sent'
    with _patch(fake):
        admin_client.post(f'/admin/newsletter/{cid}/send', data={'confirm': 'yes'})
    assert len(fake.broadcasts) == 1 and _reload(cid).status == 'sent'


def test_unstick_only_after_15_minutes_and_checks_resend(admin_client, nl_app):
    from app.admin_newsletter import _utcnow
    nl_app.config.update(NL_ENV)
    fresh = _draft(status='sending', sending_started_at=_utcnow())
    old_unsent = _draft(status='sending', sending_started_at=_utcnow() - timedelta(minutes=20),
                        provider_message_id='b1')
    old_sent = _draft(status='sending', sending_started_at=_utcnow() - timedelta(minutes=20),
                      provider_message_id='b2')
    fake = FakeResend()
    fake.broadcasts = {'b1': {'status': 'draft'}, 'b2': {'status': 'sent'}}

    page = admin_client.get(f'/admin/newsletter/{old_unsent}').get_data(as_text=True)
    assert 'Mark as not sent' in page
    assert 'Mark as not sent' not in admin_client.get(f'/admin/newsletter/{fresh}').get_data(as_text=True)

    with _patch(fake):
        admin_client.post(f'/admin/newsletter/{fresh}/unstick')
        admin_client.post(f'/admin/newsletter/{old_unsent}/unstick')
        admin_client.post(f'/admin/newsletter/{old_sent}/unstick')
    assert _reload(fresh).status == 'sending'
    assert _reload(old_unsent).status == 'failed'
    assert _reload(old_sent).status == 'sent'
    assert not fake.sends()


# ============ PDF attachment ============

VALID_PDF = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n' + b'0' * 200 + b'\n%%EOF'


def test_pdf_attachment_rejects_fake_and_accepts_real(admin_client, nl_app):
    # A non-PDF renamed to .pdf passes WTForms' extension check but must
    # still be rejected by the magic-byte check (app/utils.py::is_valid_pdf_file),
    # same as the e-book PDF upload.
    r = admin_client.post('/admin/newsletter/compose', data={
        'action': 'save', 'subject': 'Hi', 'body_text': 'Body',
        'pdf': (io.BytesIO(b'not a real pdf, just text'), 'fake.pdf')},
        content_type='multipart/form-data')
    assert r.status_code == 200
    assert 'does not look like a valid PDF' in r.get_data(as_text=True)
    assert NewsletterCampaign.query.count() == 0

    # A real PDF is accepted, stored, and shown with its filename + size.
    r = admin_client.post('/admin/newsletter/compose', data={
        'action': 'save', 'subject': 'Hi', 'body_text': 'Body',
        'pdf': (io.BytesIO(VALID_PDF), 'bulletin.pdf')},
        content_type='multipart/form-data')
    assert r.status_code == 302
    c = NewsletterCampaign.query.one()
    assert c.pdf_attachment_path and c.pdf_attachment_path.startswith('uploads/newsletter/')

    page = admin_client.get(f'/admin/newsletter/{c.id}').get_data(as_text=True)
    assert 'bulletin.pdf' in page
    assert 'Remove attachment' in page


def test_pdf_attachment_link_in_email_and_test_send(admin_client, nl_app):
    nl_app.config.update(NL_ENV)
    cid = _draft()

    # No attachment yet: the rendered email (and its test-send copy) has
    # no download link.
    page = admin_client.get(f'/admin/newsletter/{cid}').get_data(as_text=True)
    assert 'Download the attached PDF' not in page

    r = admin_client.post(f'/admin/newsletter/{cid}/edit', data={
        'action': 'save', 'subject': 'Sunday', 'body_text': 'Come!',
        'pdf': (io.BytesIO(VALID_PDF), 'order-of-service.pdf')},
        content_type='multipart/form-data')
    assert r.status_code == 302
    c = _reload(cid)
    assert c.pdf_attachment_path

    page = admin_client.get(f'/admin/newsletter/{cid}').get_data(as_text=True)
    assert 'Download the attached PDF' in page
    assert 'order-of-service.pdf' in page

    fake = FakeResend()
    with _patch(fake):
        admin_client.post(f'/admin/newsletter/{cid}/test')
    assert len(fake.emails) == 1
    assert 'Download the attached PDF' in fake.emails[0]['html']
    assert '/static/uploads/newsletter/' in fake.emails[0]['html']


def test_remove_pdf_attachment_clears_path_and_link(admin_client, nl_app):
    nl_app.config.update(NL_ENV)
    cid = _draft()
    r = admin_client.post(f'/admin/newsletter/{cid}/edit', data={
        'action': 'save', 'subject': 'Sunday', 'body_text': 'Come!',
        'pdf': (io.BytesIO(VALID_PDF), 'bulletin.pdf')},
        content_type='multipart/form-data')
    assert r.status_code == 302
    c = _reload(cid)
    stored_path = c.pdf_attachment_path
    assert stored_path

    r = admin_client.post(f'/admin/newsletter/{cid}/remove-pdf', data={})
    assert r.status_code == 302
    c = _reload(cid)
    assert c.pdf_attachment_path is None

    page = admin_client.get(f'/admin/newsletter/{cid}').get_data(as_text=True)
    assert 'Download the attached PDF' not in page
    assert 'Remove attachment' not in page

    fake = FakeResend()
    with _patch(fake):
        admin_client.post(f'/admin/newsletter/{cid}/test')
    assert 'Download the attached PDF' not in fake.emails[0]['html']


def test_csrf_required_on_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{tmp_path / 'csrf.db'}")
    monkeypatch.setattr(config_module.TestingConfig, 'WTF_CSRF_ENABLED', True)
    monkeypatch.setattr(config_module.TestingConfig, 'CACHE_TYPE', 'SimpleCache')
    app = create_app('testing')
    with app.app_context():
        _db.create_all()
        r = app.test_client().post('/admin/newsletter/preview', data={'subject': 'x'})
        assert r.status_code == 400
        _db.session.remove()
