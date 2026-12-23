"""
Admin workflow gaps fixed from the site audit: Prayer Requests and Contact
Messages were previously read-only inboxes (no way to triage or clear
them out); Newsletter subscribers could only be added by the public
signup form; Members had an import but no matching export.
"""
from unittest import mock

import pytest

from app.models import ContactMessage, NewsletterSubscriber, PrayerRequest


@pytest.fixture(autouse=True)
def _skip_email_deliverability_check():
    """validate_email() does a real MX/A DNS lookup (app/utils.py) — fine
    in production, a flaky/offline dependency in a test run, and
    'example.com' itself has no deliverable MX record. Keep syntax
    checking (so 'not-an-email' still fails) but drop check_deliverability,
    same workaround as tests/test_volunteer.py / tests/test_ebook_purchases.py."""
    from email_validator import validate_email as _real_validate_email, EmailNotValidError

    def _lenient(email):
        if not email:
            return False
        try:
            _real_validate_email(email, check_deliverability=False)
            return True
        except EmailNotValidError:
            return False

    with mock.patch('app.admin.validate_email', side_effect=_lenient):
        yield


def test_prayer_request_toggle_handled(app, db, logged_in_admin_client):
    pr = PrayerRequest(name='Ama', email='ama@example.com', topic='Healing', message='Please pray')
    db.session.add(pr)
    db.session.commit()

    r = logged_in_admin_client.post(f'/admin/prayer-requests/{pr.id}/toggle-handled',
                                     data={}, follow_redirects=True)
    assert r.status_code == 200
    assert PrayerRequest.query.get(pr.id).is_handled is True

    logged_in_admin_client.post(f'/admin/prayer-requests/{pr.id}/toggle-handled', data={})
    assert PrayerRequest.query.get(pr.id).is_handled is False


def test_prayer_request_delete(app, db, logged_in_admin_client):
    pr = PrayerRequest(name='Kofi', email='kofi@example.com', topic='Family', message='Pray for my family')
    db.session.add(pr)
    db.session.commit()
    pr_id = pr.id

    r = logged_in_admin_client.post(f'/admin/prayer-requests/{pr_id}/delete', data={}, follow_redirects=True)
    assert r.status_code == 200
    assert PrayerRequest.query.get(pr_id) is None


def test_prayer_requests_filter_by_status(app, db, logged_in_admin_client):
    handled = PrayerRequest(name='A', email='a@example.com', topic='T', message='M', is_handled=True)
    unhandled = PrayerRequest(name='B', email='b@example.com', topic='T', message='M', is_handled=False)
    db.session.add_all([handled, unhandled])
    db.session.commit()

    r = logged_in_admin_client.get('/admin/prayer-requests?status=handled')
    assert b'b@example.com' not in r.data
    assert b'a@example.com' in r.data

    r = logged_in_admin_client.get('/admin/prayer-requests?status=unhandled')
    assert b'a@example.com' not in r.data
    assert b'b@example.com' in r.data


def test_contact_message_toggle_handled_and_delete(app, db, logged_in_admin_client):
    msg = ContactMessage(name='Yaw', email='yaw@example.com', subject='Hello', message='Hi there')
    db.session.add(msg)
    db.session.commit()
    msg_id = msg.id

    logged_in_admin_client.post(f'/admin/messages/{msg_id}/toggle-handled', data={})
    assert ContactMessage.query.get(msg_id).is_handled is True

    r = logged_in_admin_client.post(f'/admin/messages/{msg_id}/delete', data={}, follow_redirects=True)
    assert r.status_code == 200
    assert ContactMessage.query.get(msg_id) is None


def test_admin_can_add_newsletter_subscriber(app, db, logged_in_admin_client):
    r = logged_in_admin_client.post('/admin/newsletter-subscribers/add',
                                     data={'email': 'NewPerson@Example.com'}, follow_redirects=True)
    assert r.status_code == 200
    sub = NewsletterSubscriber.query.filter_by(email='newperson@example.com').first()
    assert sub is not None


def test_admin_cannot_add_duplicate_or_invalid_subscriber(app, db, logged_in_admin_client):
    db.session.add(NewsletterSubscriber(email='dupe@example.com'))
    db.session.commit()

    r = logged_in_admin_client.post('/admin/newsletter-subscribers/add',
                                     data={'email': 'dupe@example.com'}, follow_redirects=True)
    assert NewsletterSubscriber.query.filter_by(email='dupe@example.com').count() == 1

    r = logged_in_admin_client.post('/admin/newsletter-subscribers/add',
                                     data={'email': 'not-an-email'}, follow_redirects=True)
    assert NewsletterSubscriber.query.filter_by(email='not-an-email').first() is None


def test_admin_can_remove_newsletter_subscriber(app, db, logged_in_admin_client):
    sub = NewsletterSubscriber(email='leaving@example.com')
    db.session.add(sub)
    db.session.commit()
    sub_id = sub.id

    r = logged_in_admin_client.post(f'/admin/newsletter-subscribers/{sub_id}/delete',
                                     data={}, follow_redirects=True)
    assert r.status_code == 200
    assert NewsletterSubscriber.query.get(sub_id) is None


def test_member_export_csv(app, db, logged_in_admin_client):
    from app.models import Member
    m = Member(full_name='Export Me', email='export.me@example.com')
    m.set_password('Str0ng!Passw0rd')
    db.session.add(m)
    db.session.commit()

    r = logged_in_admin_client.get('/admin/members/export.csv')
    assert r.status_code == 200
    assert r.mimetype == 'text/csv'
    body = r.data.decode('utf-8-sig')
    assert 'Export Me' in body
    assert 'export.me@example.com' in body
