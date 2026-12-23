"""
E-book categories + paid-download feature (owner's "sample to try"):

- the legacy-category migration (old 'worship'/'leadership' strings still
  resolve correctly after migrate_legacy_categories())
- the guarded status-transition helper (_set_ebook_purchase_status_once)
  can't double-process, same pattern as _set_donation_status_once
- a full purchase flow using the same mocked-Paystack-HTTP-call pattern as
  tests/test_integrations_paystack.py / tests/test_giving.py (no real
  Paystack calls)
- download gating: free book downloadable by anyone, paid book blocked
  until purchase completes, blocked for a different member's purchase
"""
import hashlib
import hmac
import json
import uuid
from decimal import Decimal
from unittest import mock

import pytest

from app import db as _db
from app.ebook_categories import migrate_legacy_categories, unique_category_slug
from app.models import Ebook, EbookCategory, EbookPurchase, Member


# --------------------------------------------------------------- fixtures

@pytest.fixture
def member(db):
    m = Member(full_name='Ama Owusu', email='ama.owusu@example.com')
    m.set_password('Str0ng!Passw0rd')
    db.session.add(m)
    db.session.commit()
    return m


@pytest.fixture
def other_member(db):
    m = Member(full_name='Kojo Mensah', email='kojo.mensah@example.com')
    m.set_password('Str0ng!Passw0rd')
    db.session.add(m)
    db.session.commit()
    return m


def _login_member(client, email, password='Str0ng!Passw0rd'):
    return client.post('/members/login', data={'email': email, 'password': password})


def _category(db, slug='leadership', name='Leadership'):
    c = EbookCategory.query.filter_by(slug=slug).first()
    if c:
        return c
    c = EbookCategory(name=name, slug=slug, display_order=1, is_active=True)
    db.session.add(c)
    db.session.commit()
    return c


def _free_ebook(db, title='Free Book'):
    category = _category(db)
    ebook = Ebook(title=title, author='A. Writer', category_id=category.id,
                  file_path='uploads/ebooks/free.pdf', is_free=True)
    db.session.add(ebook)
    db.session.commit()
    return ebook


def _paid_ebook(db, title='Paid Book', price=Decimal('25.00')):
    category = _category(db)
    ebook = Ebook(title=title, author='A. Writer', category_id=category.id,
                  file_path='uploads/ebooks/paid.pdf', is_free=False, price_ghs=price)
    db.session.add(ebook)
    db.session.commit()
    return ebook


def _pending_purchase(db, ebook, email='buyer@example.com', member_id=None, reference=None):
    p = EbookPurchase(
        ebook_id=ebook.id, member_id=member_id, email=email,
        paystack_reference=reference or ('EBK-' + uuid.uuid4().hex),
        status='pending',
    )
    db.session.add(p)
    db.session.commit()
    return p


def _sign(app, body_bytes):
    secret = app.config['PAYSTACK_SECRET_KEY']
    return hmac.new(secret.encode('utf-8'), body_bytes, hashlib.sha512).hexdigest()


def _webhook_payload(reference, amount_ghs, status='success'):
    return json.dumps({
        'event': 'charge.success',
        'data': {
            'reference': reference,
            'status': status,
            'amount': round(amount_ghs * 100),
            'currency': 'GHS',
        }
    }).encode('utf-8')


# --------------------------------------------------------- category migration

def test_migrate_legacy_categories_is_idempotent_and_seeds_three(app, db):
    summary = migrate_legacy_categories()
    assert summary['categories_created'] == 3
    slugs = {c.slug for c in EbookCategory.query.all()}
    assert slugs == {'worship', 'leadership', 'books'}

    # Re-running creates nothing new.
    summary2 = migrate_legacy_categories()
    assert summary2['categories_created'] == 0
    assert EbookCategory.query.count() == 3


def test_migrate_legacy_categories_backfills_old_string_rows(app, db):
    # Simulate pre-migration rows: the old flat `category` string, no FK yet.
    worship_book = Ebook(title='Old Worship Book', author='X', category='worship')
    leadership_book = Ebook(title='Old Leadership Book', author='Y', category='leadership')
    unrecognized = Ebook(title='Mystery Book', author='Z', category='something-else')
    db.session.add_all([worship_book, leadership_book, unrecognized])
    db.session.commit()

    summary = migrate_legacy_categories()
    assert summary['ebooks_linked'] == 2

    db.session.refresh(worship_book)
    db.session.refresh(leadership_book)
    db.session.refresh(unrecognized)

    worship = EbookCategory.query.filter_by(slug='worship').first()
    leadership = EbookCategory.query.filter_by(slug='leadership').first()
    assert worship_book.category_id == worship.id
    assert leadership_book.category_id == leadership.id
    # An old value that doesn't match a known category is left NULL, never guessed.
    assert unrecognized.category_id is None

    # The deprecated string column is left untouched (never dropped/rewritten).
    assert worship_book.category == 'worship'


def test_get_ebooks_by_category_resolves_after_migration(app, db):
    migrate_legacy_categories()
    worship = EbookCategory.query.filter_by(slug='worship').first()
    book = Ebook(title='Worship Matters', author='Bob K.', category_id=worship.id, is_free=True)
    db.session.add(book)
    db.session.commit()

    from app.utils import get_ebooks_by_category
    results = get_ebooks_by_category('worship')
    assert [b.title for b in results] == ['Worship Matters']


def test_unique_category_slug_dedupes(app, db):
    _category(db, slug='books', name='Books')
    assert unique_category_slug('Books') == 'books-2'
    assert unique_category_slug('Something New') == 'something-new'


# --------------------------------------------------- guarded status helper

def test_set_ebook_purchase_status_once_cannot_double_process(app, db):
    from app.routes import _set_ebook_purchase_status_once

    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook)

    assert _set_ebook_purchase_status_once(purchase.id, 'completed') is True
    # A second attempt from the same starting state is a no-op.
    assert _set_ebook_purchase_status_once(purchase.id, 'completed') is False
    # A late "failed" transition must never downgrade a completed purchase.
    assert _set_ebook_purchase_status_once(purchase.id, 'failed') is False

    db.session.refresh(purchase)
    assert purchase.status == 'completed'


# ------------------------------------------------------------- purchase init

def test_purchase_init_rejects_free_ebook(app, client, db):
    ebook = _free_ebook(db)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    app.config['PAYSTACK_PUBLIC_KEY'] = 'pk_test_' + 'b' * 40
    r = client.post(f'/api/ebooks/{ebook.id}/purchase/init', json={'email': 'guest@example.com'})
    assert r.status_code == 400


def test_purchase_init_without_keys_returns_503(app, client, db, monkeypatch):
    ebook = _paid_ebook(db)
    # This dev environment's .env may already provide real Paystack keys —
    # app/integrations.py::_env_value() falls back to os.getenv() whenever
    # app.config is blank, so both have to be cleared to test the
    # "not configured yet" path on purpose (same as
    # tests/test_integrations_paystack.py's fixture).
    monkeypatch.delenv('PAYSTACK_SECRET_KEY', raising=False)
    monkeypatch.delenv('PAYSTACK_PUBLIC_KEY', raising=False)
    app.config['PAYSTACK_SECRET_KEY'] = ''
    app.config['PAYSTACK_PUBLIC_KEY'] = ''
    r = client.post(f'/api/ebooks/{ebook.id}/purchase/init', json={'email': 'guest@example.com'})
    assert r.status_code == 503


def test_purchase_init_requires_valid_email(app, client, db):
    ebook = _paid_ebook(db)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    app.config['PAYSTACK_PUBLIC_KEY'] = 'pk_test_' + 'b' * 40
    r = client.post(f'/api/ebooks/{ebook.id}/purchase/init', json={'email': 'not-an-email'})
    assert r.status_code == 400


def test_purchase_init_creates_pending_row_with_ebk_prefix(app, client, db):
    ebook = _paid_ebook(db, price=Decimal('25.00'))
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    app.config['PAYSTACK_PUBLIC_KEY'] = 'pk_test_' + 'b' * 40
    with mock.patch('app.routes.validate_email', return_value=True):
        r = client.post(f'/api/ebooks/{ebook.id}/purchase/init', json={'email': 'guest@example.com'})
    assert r.status_code == 201
    body = r.get_json()
    assert body['reference'].startswith('EBK-')
    assert body['amount'] == 25.0
    purchase = EbookPurchase.query.filter_by(paystack_reference=body['reference']).first()
    assert purchase is not None and purchase.status == 'pending' and purchase.email == 'guest@example.com'


def test_purchase_init_uses_logged_in_member_email(app, client, db, member):
    ebook = _paid_ebook(db)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    app.config['PAYSTACK_PUBLIC_KEY'] = 'pk_test_' + 'b' * 40
    _login_member(client, member.email)
    with mock.patch('app.routes.validate_email', return_value=True):
        r = client.post(f'/api/ebooks/{ebook.id}/purchase/init', json={})
    assert r.status_code == 201
    body = r.get_json()
    assert body['email'] == member.email
    purchase = EbookPurchase.query.filter_by(paystack_reference=body['reference']).first()
    assert purchase.member_id == member.id


# ----------------------------------------------------------- purchase verify

def _verify_resp(purchase):
    r = mock.Mock()
    r.json.return_value = {'status': True, 'data': {
        'status': 'success', 'amount': int(purchase.ebook.price_ghs * 100), 'currency': 'GHS'}}
    return r


def test_purchase_verify_completes_and_returns_download_url(app, client, db):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    with mock.patch('app.paystack_client.requests.get', return_value=_verify_resp(purchase)):
        r = client.post('/api/ebooks/purchase/verify', json={'reference': purchase.paystack_reference})
    assert r.status_code == 200
    body = r.get_json()
    assert body['success'] is True
    assert f'/ebooks/{ebook.id}/download' in body['download_url']
    assert purchase.paystack_reference in body['download_url']
    db.session.refresh(purchase)
    assert purchase.status == 'completed'


def test_purchase_verify_unknown_reference_404s(app, client, db):
    r = client.post('/api/ebooks/purchase/verify', json={'reference': 'EBK-' + uuid.uuid4().hex})
    assert r.status_code == 404


# -------------------------------------------------------------------- webhook

def test_webhook_routes_ebk_reference_to_ebook_purchase(app, client, db):
    ebook = _paid_ebook(db, price=Decimal('25.00'))
    purchase = _pending_purchase(db, ebook)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40

    body = _webhook_payload(purchase.paystack_reference, float(ebook.price_ghs))
    signature = _sign(app, body)
    r = client.post('/api/paystack/webhook', data=body, content_type='application/json',
                    headers={'X-Paystack-Signature': signature})
    assert r.status_code == 200
    db.session.refresh(purchase)
    assert purchase.status == 'completed'


def test_webhook_does_not_confuse_giving_and_ebook_references(app, client, db):
    """A Giving reference (plain uuid4 hex, no EBK- prefix) must never be
    looked up in ebook_purchases, and vice versa."""
    from app.models import Giving

    ebook = _paid_ebook(db, price=Decimal('10.00'))
    purchase = _pending_purchase(db, ebook)
    donation = Giving(amount=10, giving_type='tithe', donor_name='D', donor_email='d@example.com',
                       paystack_reference=uuid.uuid4().hex, status='pending')
    db.session.add(donation)
    db.session.commit()

    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40

    # The Giving-shaped reference completes the donation, not the purchase.
    body = _webhook_payload(donation.paystack_reference, 10)
    r = client.post('/api/paystack/webhook', data=body, content_type='application/json',
                    headers={'X-Paystack-Signature': _sign(app, body)})
    assert r.status_code == 200
    db.session.refresh(donation)
    db.session.refresh(purchase)
    assert donation.status == 'completed'
    assert purchase.status == 'pending'  # untouched

    # And the EBK- reference completes only the purchase.
    body2 = _webhook_payload(purchase.paystack_reference, 10)
    r2 = client.post('/api/paystack/webhook', data=body2, content_type='application/json',
                     headers={'X-Paystack-Signature': _sign(app, body2)})
    assert r2.status_code == 200
    db.session.refresh(purchase)
    assert purchase.status == 'completed'


def test_duplicate_webhook_delivery_for_ebook_purchase_is_idempotent(app, client, db):
    ebook = _paid_ebook(db, price=Decimal('25.00'))
    purchase = _pending_purchase(db, ebook)
    app.config['PAYSTACK_SECRET_KEY'] = 'sk_test_' + 'a' * 40
    body = _webhook_payload(purchase.paystack_reference, float(ebook.price_ghs))
    headers = {'X-Paystack-Signature': _sign(app, body)}

    first = client.post('/api/paystack/webhook', data=body, content_type='application/json', headers=headers)
    second = client.post('/api/paystack/webhook', data=body, content_type='application/json', headers=headers)
    assert first.status_code == 200 and second.status_code == 200
    db.session.refresh(purchase)
    assert purchase.status == 'completed'


# --------------------------------------------------------- download gating

def test_free_ebook_downloadable_by_anyone(app, client, db):
    ebook = _free_ebook(db)
    # No file on disk is needed to prove the *gate* passes — a 404 from
    # send_from_directory (missing file) is a different failure than the
    # 403 the gate itself would raise, so assert it's not 403.
    r = client.get(f'/ebooks/{ebook.id}/download')
    assert r.status_code != 403


def test_paid_ebook_blocked_without_purchase(app, client, db):
    ebook = _paid_ebook(db)
    r = client.get(f'/ebooks/{ebook.id}/download')
    assert r.status_code == 403


def test_paid_ebook_blocked_for_pending_purchase(app, client, db):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook)
    r = client.get(f'/ebooks/{ebook.id}/download?reference={purchase.paystack_reference}')
    assert r.status_code == 403


def test_paid_ebook_unlocked_by_guest_reference_after_completion(app, client, db):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook)
    purchase.status = 'completed'
    db.session.commit()
    r = client.get(f'/ebooks/{ebook.id}/download?reference={purchase.paystack_reference}')
    assert r.status_code != 403


def test_paid_ebook_reference_is_scoped_to_its_own_ebook(app, client, db):
    ebook = _paid_ebook(db, title='Book One')
    other_ebook = _paid_ebook(db, title='Book Two')
    purchase = _pending_purchase(db, ebook)
    purchase.status = 'completed'
    db.session.commit()
    # The reference proves purchase of `ebook`, not `other_ebook`.
    r = client.get(f'/ebooks/{other_ebook.id}/download?reference={purchase.paystack_reference}')
    assert r.status_code == 403


def test_paid_ebook_unlocked_for_purchasing_member(app, client, db, member):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook, email=member.email, member_id=member.id)
    purchase.status = 'completed'
    db.session.commit()
    _login_member(client, member.email)
    r = client.get(f'/ebooks/{ebook.id}/download')
    assert r.status_code != 403


def test_paid_ebook_blocked_for_a_different_members_purchase(app, client, db, member, other_member):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook, email=member.email, member_id=member.id)
    purchase.status = 'completed'
    db.session.commit()
    # other_member is logged in, but the completed purchase belongs to member.
    _login_member(client, other_member.email)
    r = client.get(f'/ebooks/{ebook.id}/download')
    assert r.status_code == 403


def test_missing_ebook_download_returns_404(app, client, db):
    r = client.get('/ebooks/999999/download')
    assert r.status_code == 404


# --------------------------------------------- admin category CRUD + delete

def test_admin_can_add_and_list_category(app, db, logged_in_admin_client):
    r = logged_in_admin_client.post('/admin/ebooks/categories/add', data={
        'name': 'Books', 'slug': '', 'description': '', 'display_order': '1', 'is_active': 'y',
    }, follow_redirects=True)
    assert r.status_code == 200
    category = EbookCategory.query.filter_by(name='Books').first()
    assert category is not None and category.slug == 'books'


# ------------------------------------------- admin purchases list page

def test_admin_purchases_list_shows_completed_purchase(app, db, logged_in_admin_client):
    ebook = _paid_ebook(db)
    purchase = _pending_purchase(db, ebook, email='buyer@example.com')
    purchase.status = 'completed'
    db.session.commit()
    r = logged_in_admin_client.get('/admin/ebooks/purchases')
    assert r.status_code == 200
    assert b'buyer@example.com' in r.data
    assert ebook.title.encode() in r.data


def test_admin_purchases_list_filters_by_status(app, db, logged_in_admin_client):
    ebook = _paid_ebook(db)
    completed = _pending_purchase(db, ebook, email='done@example.com')
    completed.status = 'completed'
    pending = _pending_purchase(db, ebook, email='waiting@example.com')
    db.session.commit()

    r = logged_in_admin_client.get('/admin/ebooks/purchases?status=completed')
    assert b'done@example.com' in r.data
    assert b'waiting@example.com' not in r.data

    r = logged_in_admin_client.get('/admin/ebooks/purchases?status=pending')
    assert b'waiting@example.com' in r.data
    assert b'done@example.com' not in r.data


# ------------------------------------------------- public page rendering

def test_category_page_renders_for_guest_member_and_after_purchase(app, client, db, member):
    """Regression coverage for two real bugs found while building this:
    (1) _ebook_card.html's macro needs `with context` to see current_user
        at all (it's imported, so Jinja hides the caller's context by
        default) — without it every page with a paid, unpurchased book
        500s for a guest.
    (2) get_ebooks_by_category() is cache.memoize()'d (the cached Ebook
        ORM objects live across requests), so its query needs
        joinedload(category_ref) — otherwise the *second* request to hit
        the warm cache raises DetachedInstanceError the moment the
        template touches e.category_ref (its DB session is long gone).
    Hitting the page twice, and as both a guest and a member, is exactly
    what's needed to catch either regression returning."""
    ebook = _paid_ebook(db, title='Spiritual Leadership')

    # First hit (guest, cold cache): must not 500 on current_user.
    r1 = client.get('/blog/leadership')
    assert r1.status_code == 200
    assert 'Buy for' in r1.get_data(as_text=True)

    # Second hit (still guest, warm cache): must not 500 on category_ref.
    r2 = client.get('/blog/leadership')
    assert r2.status_code == 200
    assert 'Buy for' in r2.get_data(as_text=True)

    # Third hit as a logged-in member: current_user.is_authenticated must
    # resolve (no guest email field), still warm cache.
    _login_member(client, member.email)
    r3 = client.get('/blog/leadership')
    assert r3.status_code == 200
    assert 'data-ebook-email' not in r3.get_data(as_text=True)

    # Once the member has a completed purchase, the card switches to a
    # Download link instead of a Buy button.
    purchase = _pending_purchase(db, ebook, email=member.email, member_id=member.id)
    purchase.status = 'completed'
    db.session.commit()
    r4 = client.get('/blog/leadership')
    assert r4.status_code == 200
    assert 'Buy for' not in r4.get_data(as_text=True)


def test_deleting_category_uncategorizes_its_books_instead_of_failing(app, db, logged_in_admin_client):
    category = _category(db, slug='leadership', name='Leadership')
    book = Ebook(title='Spiritual Leadership', author='J. O. Sanders', category_id=category.id, is_free=True)
    db.session.add(book)
    db.session.commit()

    r = logged_in_admin_client.post(f'/admin/ebooks/categories/{category.id}/delete', follow_redirects=True)
    assert r.status_code == 200
    assert EbookCategory.query.get(category.id) is None

    db.session.refresh(book)
    assert book.category_id is None  # uncategorized, never deleted
