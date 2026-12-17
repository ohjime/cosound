"""Post-commit invalidations, separate from the receiver transport.

A playback revision is a UUID and metadata/presence changes needn't change it.
Use one atomic Redis counter per player, floored at Unix microseconds on each
commit so a restart or eviction can recover. No event history. Read it *before* reading the player
so a concurrent commit can never be acknowledged by an older snapshot.
Clients also refetch unconditionally at connect and periodically, including
after Redis failures. The database remains authoritative.
"""

import asyncio
import logging
import time
from functools import lru_cache, partial

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

logger = logging.getLogger(__name__)

# The cache is shared by web and prediction workers. Apply the time floor and
# increment atomically, even when workers commit in the same microsecond.
_ADVANCE = """
local prior = redis.call('GET', KEYS[1])
if not prior or tonumber(prior) < tonumber(ARGV[1]) then
    redis.call('SET', KEYS[1], ARGV[1])
end
local version = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], 86400)
return version
"""


def dashboard_group_name(player_id):
    return f"dashboard.player.{player_id}"


@lru_cache(maxsize=1)
def _redis(url):
    return Redis.from_url(
        url, socket_connect_timeout=0.3, socket_timeout=0.3, retry=Retry(NoBackoff(), 0)
    )


def dashboard_version(player_id, *, advance=False):
    key = f"dashboard:version:{player_id}"
    seed = time.time_ns() // 1000
    try:
        client = _redis(settings.REDIS_URL)
        if advance:
            return client.eval(_ADVANCE, 1, key, seed)
        # No key allocation for reads (including requests for unknown IDs).
        return int(client.get(key) or seed)
    except RedisError:
        # Keep the read-only dashboard available during a transport outage.
        logger.warning("Dashboard counter unavailable for player %s", player_id)
        return seed


async def _send(player_id, version, reason):
    async with asyncio.timeout(getattr(settings, "PLAYER_EVENT_PUBLISH_TIMEOUT", 2.0)):
        await get_channel_layer().group_send(dashboard_group_name(player_id), {
            "type": "dashboard.changed", "version": version, "reason": reason,
        })


def _publish(player_id, reason):
    try:
        version = dashboard_version(player_id, advance=True)
        async_to_sync(_send)(player_id, version, reason)
    except Exception:
        logger.warning("Could not notify dashboard for player %s", player_id, exc_info=True)


def notify_dashboard(player_id, reason, *, using=None):
    """Schedule a small invalidation. Never pass payloads or credentials as reasons."""
    if settings.OPERATOR_DASHBOARD_ENABLED:
        transaction.on_commit(partial(_publish, player_id, reason), using=using)
