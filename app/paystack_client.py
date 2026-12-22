"""
Paystack keys + the few Paystack API calls this site makes.

Keys are read at CALL TIME through app/integrations.py::get_integration
(developer-saved value in /admin/integrations > config/.env), so a key
entered in the dashboard takes effect on the next request, no restart.
Never read PAYSTACK_* from current_app.config / os.environ directly.

Plain `requests`, no SDK. Secret keys are never logged or returned; error
messages pass through `_redact()` before they reach a caller.
"""

import logging

import requests

from app.integrations import get_integration, paystack_key_mode

log = logging.getLogger(__name__)

API_BASE = 'https://api.paystack.co'
TIMEOUT = 10  # seconds


def secret_key():
    return (get_integration('PAYSTACK_SECRET_KEY', '') or '').strip()


def public_key():
    return (get_integration('PAYSTACK_PUBLIC_KEY', '') or '').strip()


def is_configured():
    """True when both keys are present (the giving page needs both)."""
    return bool(secret_key() and public_key())


def status():
    """Summary for the admin page. Never contains a key value."""
    sk, pk = secret_key(), public_key()
    sk_mode, pk_mode = paystack_key_mode(sk), paystack_key_mode(pk)
    return {
        'configured': bool(sk and pk),
        'has_secret': bool(sk),
        'has_public': bool(pk),
        'mode': sk_mode or pk_mode,
        'secret_mode': sk_mode,
        'public_mode': pk_mode,
        'mismatch': bool(sk_mode and pk_mode and sk_mode != pk_mode),
    }


def _redact(text, key):
    text = str(text or '')
    if key:
        text = text.replace(key, '[redacted]')
    return text


def verify_transaction(reference):
    """GET /transaction/verify/<reference>. Returns (payload, data) or
    (None, None) if not configured / unreachable / not JSON. `reference`
    must already be validated by the caller (it goes into the URL path)."""
    sk = secret_key()
    if not sk:
        log.error('Paystack secret key is not configured')
        return None, None
    try:
        resp = requests.get(f'{API_BASE}/transaction/verify/{reference}',
                            headers={'Authorization': f'Bearer {sk}'}, timeout=TIMEOUT)
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        log.error('paystack verify request error: %s', type(exc).__name__)
        return None, None
    if not isinstance(payload, dict):
        return None, None
    return payload, (payload.get('data') or {})


def test_connection():
    """Harmless authenticated read (list one GHS bank) with the current
    secret key. Returns {'ok': bool, 'message': str}; never leaks the key."""
    sk = secret_key()
    if not sk:
        return {'ok': False, 'message': 'No Paystack secret key is set.'}
    try:
        resp = requests.get(f'{API_BASE}/bank', params={'currency': 'GHS', 'perPage': 1},
                            headers={'Authorization': f'Bearer {sk}'}, timeout=TIMEOUT)
    except requests.RequestException as exc:
        return {'ok': False, 'message': f'Could not reach Paystack ({type(exc).__name__}).'}
    try:
        body = resp.json()
    except ValueError:
        body = {}
    if resp.status_code == 200 and body.get('status') is True:
        mode = paystack_key_mode(sk)
        return {'ok': True, 'message': f'Connected to Paystack ({mode or "unknown"} mode).'}
    if resp.status_code in (401, 403):
        return {'ok': False, 'message': 'Paystack rejected the secret key (invalid or revoked).'}
    msg = _redact(body.get('message') if isinstance(body, dict) else '', sk)[:200]
    return {'ok': False, 'message': f'Paystack error (HTTP {resp.status_code}){": " + msg if msg else ""}.'}
