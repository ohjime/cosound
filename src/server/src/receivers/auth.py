"""Shared X-API-Key authentication for HTTP and the player socket."""

from dataclasses import dataclass
from secrets import compare_digest

from django.conf import settings
from django.db.models.functions import Length
from django.views.decorators.debug import sensitive_variables

from core.models import Player
from receivers.models import LegacyTokenUse, Receiver, token_digest


@dataclass(frozen=True)
class PlayerCredentials:
    player: Player
    receiver: Receiver | None


@sensitive_variables("key")
def authenticate_player(key: str | None) -> PlayerCredentials | None:
    if not key or len(key) > 64 or not key.isascii() or not key.isprintable():
        return None
    if len(key) == 43:  # secrets.token_urlsafe(32)
        digest = token_digest(key)
        receiver = (
            Receiver.objects.select_related("player__program", "player__manager")
            .filter(token_hash=digest).first()
        )
        if receiver is not None:
            # A revoked credential must never fall through to legacy auth.
            if not compare_digest(receiver.token_hash, digest) or not receiver.mark_seen():
                return None
            return PlayerCredentials(receiver.player, receiver)

    if not settings.RECEIVER_LEGACY_TOKENS_ENABLED:
        return None
    # Keep the full key out of SQL even with query logging enabled. Use the
    # indexed prefix to narrow candidates, including for older custom keys.
    prefix = key[:min(8, len(key) // 2)]
    candidates = (
        Player.objects.select_related("program", "manager")
        .alias(token_length=Length("token"))
        .filter(token_length=len(key), token__startswith=prefix)
    )
    for player in candidates:
        if compare_digest(player.token, key):
            LegacyTokenUse.record(player)
            return PlayerCredentials(player, None)
    return None
