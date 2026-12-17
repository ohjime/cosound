"""Rolling login limits shared by all sessions and server workers.

The per-address limits and each code's five-guess budget are what stop
guessing: at most 25 guesses per address per hour against a million codes.
The per-IP limits only cap mail and account creation from one network, so
they leave room for a campus where many people share one public address.
Production must see real client addresses: the web container trusts the
X-Forwarded-For that Caddy sets (see docker/docker-compose.yml).
"""

import time
from contextlib import contextmanager

from django.core.cache import cache
from django.db import transaction
from django.utils.crypto import salted_hmac


# (attempts, window in seconds)
SEND_PER_EMAIL = (5, 3600)
SEND_PER_IP = (60, 600)
VERIFY_PER_EMAIL = (10, 600)
VERIFY_PER_IP = (150, 600)


class LoginThrottled(Exception):
    pass


def _key(scope, value):
    digest = salted_hmac(scope, value, algorithm="sha256").hexdigest()
    return f"login:{scope}:{digest}"


@contextmanager
def _lock(key):
    # DatabaseCache.incr() is a read followed by a write. Serialize even the
    # first request for a key via a unique cache.add() inside the transaction.
    # Other backends can report contention immediately. Fail closed in that case.
    lock = f"{key}:lock"
    if not cache.add(lock, True, timeout=10):
        raise LoginThrottled
    try:
        yield
    finally:
        cache.delete(lock)


def _recent(key, now, limit, window):
    times = [t for t in cache.get(key, ()) if t > now - window]
    if len(times) >= limit:
        raise LoginThrottled
    return times + [now]


@contextmanager
def login_attempt(request, email, *, verify):
    # Shared networks get more headroom. Only the server can establish the
    # client address behind a trusted proxy. Never parse X-Forwarded-For here.
    ip = request.META.get("REMOTE_ADDR") or "unknown"
    if verify:
        action = "verify"
        email_limit, email_window = VERIFY_PER_EMAIL
        ip_limit, ip_window = VERIFY_PER_IP
    else:
        action = "send"
        email_limit, email_window = SEND_PER_EMAIL
        ip_limit, ip_window = SEND_PER_IP

    # Sending a replacement and checking the previous code must serialize
    # against each other, while retaining independent limits.
    email_key = _key("email", email.strip().lower())
    email_history = f"{email_key}:{action}"
    ip_key = _key(f"{action}:ip", ip)
    # One transaction protects both limits and either the account + queued
    # email or the per-code guess budget. No SMTP call happens here.
    with transaction.atomic(), _lock(ip_key), _lock(email_key):
        now = time.time()
        ips = _recent(ip_key, now, ip_limit, ip_window)
        emails = _recent(email_history, now, email_limit, email_window)
        # DatabaseCache truncates expiration to whole seconds. The timestamps
        # above enforce the exact window even at the subsecond boundary.
        cache.set(ip_key, ips, timeout=ip_window + 1)
        cache.set(email_history, emails, timeout=email_window + 1)
        yield
