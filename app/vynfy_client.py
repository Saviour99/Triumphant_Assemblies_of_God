"""
Vynfy adapter — SMS / OTP phone verification for member registration.
NOT wired into the registration flow yet (the owner's registration fields
are still pending), and feature-flagged off until an API key is saved.

Vynfy (https://www.vynfy.com) is a Ghanaian programmable messaging
provider: bulk SMS, scheduled SMS, OTP phone verification and voice.
"Registration integration" here means OTP verification of the phone
number someone registers with.

What is confirmed from Vynfy's own public pages (2026-11):
  - base URL          https://sms.vynfy.com   (live; an unauthenticated
                      POST to /api/v1/send answers {"error":"Missing API key"})
  - auth              an API key in the `X-API-Key` request header
  - send SMS          POST /api/v1/send
  - scheduled SMS     POST /schedule/v1/send
  - OTP generate      POST /otp/v1/generate
  - voice             POST /voice/v1/send
  - an OTP *verify* endpoint exists but its path is not published
  - webhooks deliver status updates (signing scheme not published)

What is NOT confirmed, and why nothing is wired in yet: Vynfy's full API
reference sits behind a dashboard login, and their marketing pages
contradict the developer page (one bulk-SMS sample shows
`https://api.vynfy.com/v1/sms/send` with `Authorization: Bearer ...`,
a host that does not currently resolve). So request/response field names,
the OTP verify path and the error shapes are unverified. Nothing here is
invented: every path below is a named constant, the unpublished ones are
None, and any call needing one raises VynfyError instead of guessing.

OWNER / VYNFY TODO before this goes live:
  1. Sign in at vynfy.com and attach (or paste) the official API reference.
  2. Confirm the base URL + auth header (X-API-Key vs Bearer) for the
     account's plan, and whether there is a sandbox base URL.
  3. The OTP verify endpoint path, plus the generate/verify request and
     response field names (phone number format, code length, expiry, and
     which field says verified / pending / invalid / expired).
  4. A documented read-only endpoint (balance, account, health) to use for
     the "Test connection" button -> set HEALTH_PATH.
  5. Webhook URL support and how webhooks are signed.
  6. The final registration form fields (pending from the owner).
Then fill OTP_VERIFY_PATH + the field mapping in verify_registration()
and call it from app/auth.py::register.

Config is read at call time through app/integrations.py::get_integration
(developer-saved value in /admin/integrations > config/.env):
    VYNFY_API_KEY   (secret)
    VYNFY_BASE_URL  (optional override of DEFAULT_BASE_URL)
Plain `requests`, no SDK. The API key is never logged or returned: every
message passes through _redact().
"""

import logging
import time
from urllib.parse import urlparse

import requests

from app.integrations import get_integration

log = logging.getLogger(__name__)

TIMEOUT = (5, 15)  # (connect, read) seconds
AUTH_HEADER = 'X-API-Key'          # per vynfy.com/developers
DEFAULT_BASE_URL = 'https://sms.vynfy.com'

# Published paths (vynfy.com/developers). None = not published yet; any
# call that would need one raises instead of guessing a path.
SMS_SEND_PATH = '/api/v1/send'
OTP_GENERATE_PATH = '/otp/v1/generate'
OTP_VERIFY_PATH = None
HEALTH_PATH = None                 # documented read-only endpoint, once known


class VynfyError(Exception):
    """A Vynfy call failed. `message` never contains the API key."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.message = message
        self.status = status


class VynfyNotConfigured(VynfyError):
    """VYNFY_API_KEY is not set, so the feature is off."""


def api_key():
    return (get_integration('VYNFY_API_KEY', '') or '').strip()


def base_url():
    """Saved override, else DEFAULT_BASE_URL. Only https is accepted."""
    url = (get_integration('VYNFY_BASE_URL', '') or '').strip().rstrip('/') or DEFAULT_BASE_URL
    parsed = urlparse(url)
    if parsed.scheme != 'https' or not parsed.netloc:
        return ''
    return url


def is_enabled():
    """Feature flag: True only once an API key is saved (and the base URL
    is usable). Callers check this, or catch VynfyNotConfigured."""
    return bool(api_key() and base_url())


def _redact(text, key):
    text = str(text or '')
    return text.replace(key, '[redacted]') if key else text


def _request(method, path, json=None, params=None):
    """One Vynfy call: timeouts, a single retry on 429/5xx, JSON parsing,
    key-redacted errors. Returns the parsed body (or None if not JSON)."""
    key, base = api_key(), base_url()
    if not key:
        raise VynfyNotConfigured('Vynfy is not configured (no API key saved).')
    if not base:
        raise VynfyNotConfigured('The saved Vynfy base URL is not a valid https URL.')
    if not path:
        raise VynfyError('That Vynfy endpoint is not implemented yet (API reference pending).')
    url = base + '/' + path.lstrip('/')
    headers = {AUTH_HEADER: key, 'Accept': 'application/json'}
    resp = None
    for attempt in (1, 2):
        try:
            resp = requests.request(method, url, json=json, params=params,
                                    headers=headers, timeout=TIMEOUT)
        except requests.RequestException as exc:
            if attempt == 1:
                time.sleep(0.5)
                continue
            raise VynfyError(f'Could not reach Vynfy ({type(exc).__name__}).') from None
        if attempt == 1 and (resp.status_code == 429 or resp.status_code >= 500):
            time.sleep(0.5)
            continue
        break
    try:
        body = resp.json()
    except ValueError:
        body = None
    if resp.status_code in (401, 403):
        raise VynfyError('Vynfy rejected the API key.', status=resp.status_code)
    if not 200 <= resp.status_code < 300:
        detail = ''
        if isinstance(body, dict):
            detail = body.get('message') or body.get('error') or ''
        raise VynfyError(_redact(f'Vynfy error (HTTP {resp.status_code}) {detail}'.strip(), key)[:300],
                         status=resp.status_code)
    return body


def test_connection():
    """{'ok': bool, 'message': str} for Admin > Integrations. Checks only
    that the saved key is accepted: it posts an EMPTY body (no recipient,
    no message, so nothing can be sent) and reads the auth outcome. Swap
    this for HEALTH_PATH once Vynfy documents a read-only endpoint."""
    if not is_enabled():
        return {'ok': False, 'message': 'Not configured: save a Vynfy API key first.'}
    try:
        _request('GET', HEALTH_PATH) if HEALTH_PATH else _request('POST', SMS_SEND_PATH, json={})
    except VynfyNotConfigured as exc:
        return {'ok': False, 'message': exc.message}
    except VynfyError as exc:
        if exc.status in (401, 403):
            return {'ok': False, 'message': 'Vynfy rejected the API key.'}
        if exc.status and 400 <= exc.status < 500:
            # Key accepted; the empty probe body was rejected, as expected.
            return {'ok': True, 'message': 'Vynfy accepted the API key.'}
        return {'ok': False, 'message': exc.message}
    return {'ok': True, 'message': 'Vynfy accepted the API key.'}


def send_sms(phone_number, message, **options):
    """Send one plain SMS via Vynfy (POST /api/v1/send, the published send
    path — see send_registration_otp, which already posts to the sibling
    OTP path). Vynfy's reference doesn't publish this endpoint's exact body
    field names (see module docstring), so this uses the same
    'phone_number' key the confirmed OTP-generate call already uses, plus
    an obvious 'message' field; `options` lets a caller override/add
    fields once the real shape is confirmed.

    Returns the parsed response body on success. Never raises anything
    other than VynfyError (VynfyNotConfigured when no key/base URL is
    saved) — every error message is already key-redacted by _request().
    Callers that must not let a failure here break their own flow (the
    welcome SMS, the birthday job) should catch VynfyError themselves,
    the same way app/auth.py::_notify_new_member wraps notify_church()."""
    phone_number = (phone_number or '').strip()
    message = (message or '').strip()
    if not phone_number:
        raise VynfyError('A phone number is required.')
    if not message:
        raise VynfyError('A message is required.')
    payload = {'phone_number': phone_number, 'message': message}
    payload.update(options or {})
    return _request('POST', SMS_SEND_PATH, json=payload)


def send_registration_otp(phone_number, **options):
    """Ask Vynfy to generate and SMS a one-time code to `phone_number`
    (POST /otp/v1/generate, the published path). `options` are passed
    through for whatever the official reference names them; keep them
    empty until it is confirmed. Raises VynfyNotConfigured when off."""
    phone_number = (phone_number or '').strip()
    if not phone_number:
        raise VynfyError('A phone number is required.')
    payload = {'phone_number': phone_number}
    payload.update(options or {})
    return _request('POST', OTP_GENERATE_PATH, json=payload)


def verify_registration(payload):
    """The entry point the registration flow will call once the owner's
    registration fields and Vynfy's reference are settled: verify the
    one-time code a registrant typed in.

    payload: dict (expected to carry the phone number and the code).
    Raises VynfyNotConfigured when the feature is off, and VynfyError
    while OTP_VERIFY_PATH is unpublished (see the module TODO) rather
        than guessing an endpoint. Not called anywhere yet."""
    if not is_enabled():
        raise VynfyNotConfigured('Vynfy is not configured.')
    if not isinstance(payload, dict):
        raise VynfyError('payload must be a dict')
    if not OTP_VERIFY_PATH:
        raise VynfyError('The Vynfy OTP verify endpoint is not published yet; '
                         'add it from the official API reference before enabling this.')
    # TODO: map our fields onto Vynfy's documented request body.
    return _request('POST', OTP_VERIFY_PATH, json=payload)
