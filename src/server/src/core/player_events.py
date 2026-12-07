"""Publish committed room mixes, invalidations, and transient player events.

Normal model saves and collection operations are wired up in player_signals.
QuerySet.update(), bulk_create(), bulk_update(), and direct SQL bypass Django
signals: callers that use them must notify_players_changed() explicitly.
Notifications aren't a durable log; clients reconcile after reconnecting and
periodically so a Redis outage never prevents a database write.
"""

import asyncio
import json
import logging
import time
from functools import partial

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from django.utils.crypto import salted_hmac

logger = logging.getLogger(__name__)
VOTE_SYNC_LEAD_SECONDS = 0.5


def player_group_name(player_id):
    return f"player.{player_id}"


def mix_credential_tag(player_id, token):
    """Bind an internal mix event to the credential that owned this snapshot."""
    return salted_hmac("cosound.player.mix", f"{player_id}:{token}", algorithm="sha256").hexdigest()


async def _send_player_changes(player_ids, event=None):
    channel_layer = get_channel_layer()
    if channel_layer is None:
        raise RuntimeError("No channel layer configured for player notifications")

    # Bound the whole batch, including connection establishment. An unavailable
    # Redis service must not hold up admin or prediction writes indefinitely.
    timeout = getattr(settings, "PLAYER_EVENT_PUBLISH_TIMEOUT", 2.0)
    async with asyncio.timeout(timeout):
        await asyncio.gather(
            *(
                channel_layer.group_send(
                    player_group_name(player_id),
                    event or {"type": "player.changed", "schema_version": 1},
                )
                for player_id in player_ids
            )
        )


def publish_player_changes(player_ids):
    """Publish committed changes without propagating messaging failures."""
    try:
        async_to_sync(_send_player_changes)(player_ids)
    except Exception:
        logger.warning("Could not publish player change notifications", exc_info=True)


def publish_current_mix(player_id, using, refresh_metadata=False):
    """Read one committed snapshot and share it with the room."""
    from core.models import Player
    from core.player_mix import player_mix

    try:
        player = Player.objects.using(using).get(pk=player_id)
        mix = player_mix(player)
        # Older sockets have a 4 KiB frame limit. Only capable clients get the
        # larger frame; an oversized or legacy timeline reconciles over HTTP.
        if mix["playback_sync"].get("version") != 1:
            return publish_player_changes([player_id])
        message = {"type": "player.changed", "schema_version": 1, "mix": mix}
        if refresh_metadata:
            message["refresh_metadata"] = True
        wire = json.dumps(message, separators=(",", ":"), allow_nan=False)
        if len(wire.encode()) > 65536:
            return publish_player_changes([player_id])
        async_to_sync(_send_player_changes)([player_id], {
            "type": "player.changed", "schema_version": 1, "player_id": player_id, "mix_wire": wire,
            "credential_tag": mix_credential_tag(player_id, player.token),
        })
    except Exception:
        logger.warning("Could not publish room mix; sending invalidation", exc_info=True)
        publish_player_changes([player_id])


def notify_players_changed(player_ids, *, using=None):
    """Capture recipient IDs now; publish only if their transaction commits."""
    player_ids = tuple(sorted({pk for pk in player_ids if pk is not None}))
    if player_ids:
        transaction.on_commit(
            partial(publish_player_changes, player_ids), using=using
        )


def publish_player_vote(player_id, vote_id, pleasant):
    """A transient acknowledgement; never include listener information."""
    try:
        async_to_sync(_send_player_changes)((player_id,), {
            "type": "player.vote_received", "schema_version": 1,
            "vote_id": vote_id, "pleasant": pleasant,
            "play_at": time.time() + VOTE_SYNC_LEAD_SECONDS,
        })
    except Exception:
        logger.warning("Could not publish player vote notification", exc_info=True)


def notify_player_vote(player_id, vote_id, pleasant, *, using=None):
    transaction.on_commit(
        partial(publish_player_vote, player_id, vote_id, pleasant), using=using
    )
