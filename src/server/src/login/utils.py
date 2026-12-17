import math
import secrets
import time
from enum import Enum, auto

from allauth.account.adapter import get_adapter
from django.core.cache import cache
from django.utils.crypto import constant_time_compare, salted_hmac
from random_username.generate import generate_username

from login.limits import LoginThrottled, login_attempt

ANON_EMAIL_DOMAIN = "anon.cosound.ca"

# Resending is the only way back to a fresh code, so it has to stay cheap for a
# stuck user without turning the endpoint into a mail cannon.
RESEND_COOLDOWN_SECONDS = 30
CODE_LIFETIME_SECONDS = 10 * 60
MAX_ATTEMPTS = 5


class CodeResult(Enum):
    VALID = auto()
    INVALID = auto()
    EXPIRED = auto()
    EXHAUSTED = auto()


def _code_digest(challenge, code):
    return salted_hmac(challenge, code, algorithm="sha256").digest()


def send_login_code(request, email):
    adapter = get_adapter(request)
    code = adapter.generate_login_code()
    challenge = f"login:code:{secrets.token_hex(16)}"
    # Only the session holding this random identifier can use the code. Keep
    # its remaining attempts outside the session so stale requests can't reset
    # them. A missing or evicted challenge always requires a new code.
    state = (_code_digest(challenge, code), MAX_ATTEMPTS)
    sent_at = time.time()
    if not cache.add(challenge, state, timeout=CODE_LIFETIME_SECONDS + 1):
        raise LoginThrottled
    adapter.send_mail("account/email/login_code", email, {"code": code})
    clear_login_state(request)
    request.session["login_challenge"] = challenge
    request.session["login_email"] = email
    request.session["login_code_sent_at"] = sent_at


def _seconds_left(request):
    sent_at = request.session.get("login_code_sent_at")
    return sent_at + CODE_LIFETIME_SECONDS - time.time() if sent_at else 0


def has_live_code(request):
    challenge = request.session.get("login_challenge")
    return bool(challenge and _seconds_left(request) > 0 and cache.get(challenge))


def check_login_code(request, email, code):
    challenge = request.session.get("login_challenge")
    if not challenge or _seconds_left(request) <= 0:
        return CodeResult.EXPIRED

    with login_attempt(request, email, verify=True):
        remaining = _seconds_left(request)
        state = cache.get(challenge)
        # Consume before comparing. Only restore the challenge if a wrong
        # answer leaves attempts, and only for the original lifetime.
        if remaining <= 0 or state is None or not cache.delete(challenge):
            return CodeResult.EXPIRED
        expected, attempts = state
        if constant_time_compare(_code_digest(challenge, code), expected):
            return CodeResult.VALID
        if attempts <= 1:
            return CodeResult.EXHAUSTED
        if not cache.add(
            challenge, (expected, attempts - 1), timeout=math.ceil(remaining) + 1
        ):
            return CodeResult.EXPIRED
        return CodeResult.INVALID


def seconds_until_resend_allowed(request):
    """Seconds left on the resend cooldown; 0 when a new code may be sent."""
    sent_at = request.session.get("login_code_sent_at")
    if not sent_at:
        return 0
    return max(0, math.ceil(RESEND_COOLDOWN_SECONDS - (time.time() - sent_at)))


def clear_login_state(request):
    challenge = request.session.pop("login_challenge", None)
    if challenge:
        cache.delete(challenge)
    # Discard any pre-upgrade plaintext code.
    request.session.pop("login_code", None)
    request.session.pop("login_email", None)
    request.session.pop("login_code_sent_at", None)


def generate_anon_username():
    """Return a single random username (e.g. 'BraveOwl42')."""
    return generate_username(1)[0]


def generate_anon_email(username):
    """Return an @anon.cosound.ca email tied to the given username."""
    return f"{username}@{ANON_EMAIL_DOMAIN}"


def is_anonymous_user(user):
    """A user is 'anonymous' if it was minted via the guest login flow."""
    if user.is_anonymous:
        return True
    if user.is_authenticated and user.email:
        return user.email.endswith(f"@{ANON_EMAIL_DOMAIN}")
    return False


