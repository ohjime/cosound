"""Vote-only links for the public site, including printed NFC tags."""

import re

from django.conf import settings
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac


def vote_key(player, *, secret=None):
    # Rotating the player's legacy key still revokes its voting links, but
    # neither that key nor a receiver credential is in a newly issued URL.
    # The signed value is also longer than any X-API-Key the receivers accept.
    signature = salted_hmac(
        "cosound.vote.player.v1", f"{player.pk}:{player.token}", secret=secret, algorithm="sha256",
    ).hexdigest()
    return f"{player.pk}.{signature}"


def vote_url(request, player):
    # Dashboard and admin hosts may have a URLconf without the vote app.
    path = reverse("vote:vote", urlconf="config.urls", query={"player": vote_key(player)})
    if request is None:
        return path
    host = request.get_host()
    if host.lower().startswith(("admin.", "player.")):
        host = host.split(".", 1)[1]
    return f"{request.scheme}://{host}{path}"


def vote_player(players, key):
    """Resolve a link within the caller's queryset and publication rules."""
    if not key or "\x00" in key:
        return None
    if len(key) <= 64:
        # Already printed tags must work even after legacy playback auth ends.
        return players.filter(token=key).first()

    match = re.fullmatch(r"([1-9][0-9]{0,18})\.[0-9a-f]{64}", key)
    if not match or int(match[1]) >= 2**63:
        return None
    player = players.filter(pk=int(match[1])).first()
    if player:
        for secret in (settings.SECRET_KEY, *settings.SECRET_KEY_FALLBACKS):
            if constant_time_compare(key, vote_key(player, secret=secret)):
                return player
    return None
