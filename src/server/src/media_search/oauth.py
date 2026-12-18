"""A single installation-wide Freesound grant, managed by a superuser."""

import base64
import hashlib
import secrets
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import FreesoundConnection
from .transport import ProviderError, get_json


FREESOUND_API = "https://freesound.org/apiv2/"
_ATTEMPT = "freesound_oauth_attempt"


def connected():
    return FreesoundConnection.objects.filter(pk=1).exists()


def callback_url(request):
    return request.build_absolute_uri(reverse("admin:media_search_freesound_callback"))


@sensitive_variables()
def begin(request):
    if not settings.FREESOUND_CLIENT_ID or not settings.FREESOUND_CLIENT_SECRET:
        raise ProviderError("Set FREESOUND_CLIENT_ID and FREESOUND_CLIENT_SECRET first.")
    if not request.is_secure():
        raise ProviderError("Connect from the HTTPS admin site.")
    verifier = secrets.token_urlsafe(32)
    state = secrets.token_urlsafe(32)
    challenge = hashlib.sha256(verifier.encode()).digest()
    request.session[_ATTEMPT] = {
        "state": state, "verifier": verifier, "started": timezone.now().timestamp(),
    }
    return FREESOUND_API + "oauth2/authorize/?" + urlencode({
        "response_type": "code", "client_id": settings.FREESOUND_CLIENT_ID,
        "redirect_uri": callback_url(request), "state": state,
        "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(challenge).decode().rstrip("="),
    })


@sensitive_variables()
def _exchange(**grant):
    data = get_json(FREESOUND_API + "oauth2/access_token/", form={
        "client_id": settings.FREESOUND_CLIENT_ID,
        "client_secret": settings.FREESOUND_CLIENT_SECRET,
        **grant,
    })
    access = data.get("access_token")
    refresh = data.get("refresh_token")
    try:
        lifetime = int(data.get("expires_in"))
    except (TypeError, ValueError, OverflowError):
        lifetime = 0
    if not 0 < lifetime <= 365 * 86400 or not all(isinstance(t, str) and t for t in (access, refresh)):
        raise ProviderError("Freesound did not provide a usable connection. Reconnect in admin.")
    FreesoundConnection.objects.update_or_create(pk=1, defaults={
        "access_token": access, "refresh_token": refresh,
        "expires_at": timezone.now() + timedelta(seconds=lifetime),
    })
    return access


@sensitive_variables()
def finish(request):
    attempt = request.session.pop(_ATTEMPT, None)
    if (
        not request.is_secure() or not attempt or "error" in request.GET
        or timezone.now().timestamp() - attempt["started"] > 600
        or not secrets.compare_digest(request.GET.get("state", "").encode(), attempt["state"].encode())
        or not request.GET.get("code")
    ):
        raise ProviderError("Freesound authorization was denied or expired. Start again.")
    _exchange(
        grant_type="authorization_code", code=request.GET["code"],
        code_verifier=attempt["verifier"], redirect_uri=callback_url(request),
    )


def disconnect(request):
    request.session.pop(_ATTEMPT, None)
    FreesoundConnection.objects.filter(pk=1).delete()


@transaction.atomic
@sensitive_variables()
def access_token():
    # Refresh rotates both tokens. Only one request may spend a refresh grant.
    grant = FreesoundConnection.objects.select_for_update().filter(pk=1).first()
    if not grant:
        raise ProviderError("Ask a superuser to connect CoSound’s Freesound account in admin to import originals.")
    if grant.expires_at > timezone.now() + timedelta(seconds=60):
        return grant.access_token
    try:
        return _exchange(grant_type="refresh_token", refresh_token=grant.refresh_token)
    except ProviderError as error:
        raise ProviderError(f"{error} If this persists, reconnect Freesound in admin.") from None
