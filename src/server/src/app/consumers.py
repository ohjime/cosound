"""Authenticated player notifications and clock synchronization probes."""

import asyncio
import json
import logging
import math
import time
from collections import deque
from contextlib import suppress
from secrets import compare_digest

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.http.request import split_domain_port, validate_host
from redis.exceptions import RedisError

from core.models import Player
from core.player_events import mix_credential_tag, player_group_name
from receivers.auth import authenticate_player
from receivers.models import LegacyTokenUse, Receiver
from receivers.status import (
    MAX_REPORTS_PER_SECOND, MAX_STATUS_BYTES, notify_status_changed, parse_status, record_status,
)

logger = logging.getLogger(__name__)
SUBSCRIPTION_REFRESH_SECONDS = 60
CHANNEL_TIMEOUT_SECONDS = 3
MAX_CLOCK_PROBES_PER_SECOND = 16


@database_sync_to_async
def authenticated_player_id(player, receiver, *, record_use):
    """Recheck the original identity without loading the whole mix on each event."""
    if receiver is not None:
        current = Receiver.objects.filter(
            pk=receiver.pk, player_id=player.pk, token_hash=receiver.token_hash, revoked_at=None,
        ).values_list("player__token", "instance_id").first()
        if current is None or (record_use and not receiver.mark_seen()):
            return None
        # The first presence or a vote-key rotation may postdate this connection.
        player.token, receiver.instance_id = current
        return player.pk
    if not settings.RECEIVER_LEGACY_TOKENS_ENABLED:
        return None
    current = Player.objects.filter(pk=player.pk).values_list("token", flat=True).first()
    if current is None or not compare_digest(current, player.token):
        return None
    if record_use:
        LegacyTokenUse.record(player)
    return player.pk


class PlayerConsumer(AsyncJsonWebsocketConsumer):
    """Each credential can subscribe only to the player it belongs to."""

    async def __call__(self, scope, receive, send):
        self.group_name = None
        self.maintenance = None
        self.close_sent = False
        self.disconnected = False
        self.clock_probes = deque()
        self.status_reports = deque()
        self.legacy_status_instance = None
        try:
            return await super().__call__(scope, receive, send)
        except RedisError:
            logger.warning("Player notification transport unavailable", exc_info=True)
            if not self.close_sent and not self.disconnected:
                await send({"type": "websocket.close", "code": 1013})
        finally:
            # Also runs if the Redis receive loop fails without a disconnect.
            if self.maintenance is not None:
                self.maintenance.cancel()
                try:
                    with suppress(asyncio.CancelledError):
                        await self.maintenance
                except Exception:
                    logger.warning("Player subscription cleanup failed", exc_info=True)
            if self.group_name is not None:
                try:
                    async with asyncio.timeout(CHANNEL_TIMEOUT_SECONDS):
                        await self.channel_layer.group_discard(
                            self.group_name, self.channel_name
                        )
                except Exception:
                    logger.warning("Could not remove player subscription", exc_info=True)

    async def connect(self):
        headers = self.scope.get("headers", [])
        hosts = [value for name, value in headers if name.lower() == b"host"]
        tokens = [value for name, value in headers if name.lower() == b"x-api-key"]
        if (
            len(hosts) != 1 or len(tokens) != 1
            or not 1 <= len(tokens[0]) <= 64
            or any(value < 33 or value > 126 for value in tokens[0])
        ):
            await self.close(code=4401)
            return
        domain, _ = split_domain_port(hosts[0].decode("latin1"))
        allowed_hosts = settings.ALLOWED_HOSTS
        if not allowed_hosts and settings.DEBUG:
            allowed_hosts = [".localhost", "127.0.0.1", "[::1]"]
        if not domain or not validate_host(domain, allowed_hosts):
            await self.close(code=4403)
            return
        # No cookie or query-string authentication: the Python player supplies
        # its existing API key in the upgrade request's header.
        self.accepts_mix = (b"x-cosound-mix-version", b"1") in headers
        # latin1 never raises on arbitrary header bytes; authenticate_player
        # rejects anything that is not printable ASCII.
        credentials = await database_sync_to_async(authenticate_player)(tokens[0].decode("latin1"))
        if credentials is None:
            await self.close(code=4401)
            return
        self.player = credentials.player
        self.player_id = self.player.pk
        self.receiver = credentials.receiver
        # The publisher tags the room snapshot with the player's vote key,
        # independent of which receiver authenticated this connection.
        self.credential_tag = mix_credential_tag(self.player_id, self.player.token)
        self.group_name = player_group_name(self.player_id)
        try:
            await self._subscribe()
        except Exception:
            logger.warning("Player subscription unavailable", exc_info=True)
            await self.close(code=1013)
            return
        await self.accept()
        # The client refreshes only after this acknowledgement, closing the gap
        # between its initial HTTP snapshot and the subscription becoming live.
        ready = {"type": "player.ready", "schema_version": 1, "sync_version": 1}
        # Older servers reject any non-clock message. Advertise support only
        # to clients that asked for it, and only while the dashboard is enabled.
        if settings.OPERATOR_DASHBOARD_ENABLED and (b"x-cosound-receiver-status-version", b"1") in headers:
            ready["receiver_status_version"] = 1
        await self.send_json(ready)
        self.maintenance = asyncio.create_task(self._maintain_subscription())

    async def _subscribe(self):
        async with asyncio.timeout(CHANNEL_TIMEOUT_SECONDS):
            await self.channel_layer.group_add(self.group_name, self.channel_name)

    async def _authorized(self, *, record_use=False):
        current_id = await authenticated_player_id(self.player, self.receiver, record_use=record_use)
        if current_id != self.player_id:
            await self.close(code=4401)
            return False
        self.credential_tag = mix_credential_tag(self.player_id, self.player.token)
        return True

    async def _maintain_subscription(self):
        try:
            while True:
                await asyncio.sleep(SUBSCRIPTION_REFRESH_SECONDS)
                if not await self._authorized(record_use=True):
                    return
                # Renew expiry for installations that remain connected for days.
                await self._subscribe()
        except Exception:
            logger.warning("Player subscription interrupted", exc_info=True)
            await self.close(code=1013)

    async def player_changed(self, event):
        if self.close_sent or self.disconnected:
            return
        tag = event.get("credential_tag")
        if tag is not None:
            if event.get("player_id") != self.player_id:
                return
            if self.receiver is not None:
                # A matching room tag alone cannot prove a receiver is active.
                if not await self._authorized() or not compare_digest(tag, self.credential_tag):
                    return
            elif not compare_digest(tag, self.credential_tag):
                # This may be a stale event on a newly authorized socket. Only
                # close if the socket's own credential is actually obsolete.
                await self._authorized()
                return
        elif not await self._authorized():
            # Invalidations (including token rotation/deletion) and older publishers.
            return
        if self.accepts_mix and event.get("player_id") == self.player_id and "mix_wire" in event:
            # Built once by the trusted room publisher from public playback fields.
            await self.send(text_data=event["mix_wire"])
        else:
            await self.send_json({"type": "player.changed", "schema_version": 1})

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        # Timestamp before parsing so clock samples exclude server processing.
        if self.close_sent or self.disconnected:
            return
        received_at = time.time()
        if (bytes_data is not None or not text_data or len(text_data) > MAX_STATUS_BYTES
                or len(text_data.encode()) > MAX_STATUS_BYTES):
            await self.close(code=1008)
            return
        try:
            probe = json.loads(text_data)
        except (ValueError, TypeError, RecursionError):
            await self.close(code=1008)
            return
        if isinstance(probe, dict) and probe.get("type") == "player.receiver_status":
            if settings.OPERATOR_DASHBOARD_ENABLED:
                await self._receiver_status(probe)
            return
        if not (
            len(text_data) <= 512
            and isinstance(probe, dict)
            and probe.get("type") == "player.time_ping"
            and type(probe.get("schema_version")) is int
            and probe["schema_version"] == 1
            and type(probe.get("id")) is int
            and 0 <= probe["id"] <= 2**53 - 1
            and type(probe.get("client_send")) in (int, float)
            and abs(probe["client_send"]) <= 1e15
            and math.isfinite(probe["client_send"])
        ):
            await self.close(code=1008)
            return
        now = time.monotonic()
        while self.clock_probes and self.clock_probes[0] <= now - 1.0:
            self.clock_probes.popleft()
        if len(self.clock_probes) >= MAX_CLOCK_PROBES_PER_SECOND:
            await self.close(code=1008)
            return
        self.clock_probes.append(now)
        await self.send_json({
            "type": "player.time_pong", "schema_version": 1,
            "id": probe["id"], "client_send": probe["client_send"],
            "server_receive": received_at, "server_send": time.time(),
        })

    async def _receiver_status(self, frame):
        # Drop bursts before schema validation or database work. Status must
        # never consume the clock probe budget or trigger a playback refresh.
        now = time.monotonic()
        while self.status_reports and self.status_reports[0] <= now - 1:
            self.status_reports.popleft()
        if len(self.status_reports) >= MAX_REPORTS_PER_SECOND:
            return
        self.status_reports.append(now)
        report = parse_status(frame)
        if report is None or self.legacy_status_instance not in (None, report.instance_id):
            return
        # Only legacy credentials need a per-socket limit on distinct IDs.
        # Credentialed receivers bind transactionally with presence instead.
        if self.receiver is None:
            self.legacy_status_instance = report.instance_id
        changed = await record_status(self.player, self.receiver, report)
        if changed is None:
            await self.close(code=4401)
        elif changed:
            notify_status_changed(self.player_id)

    async def player_vote_received(self, event):
        vote_id = event.get("vote_id")
        pleasant = event.get("pleasant")
        if (
            type(vote_id) is int and vote_id > 0
            and type(pleasant) is int and pleasant in (0, 1)
            and await self._authorized()
        ):
            message = {
                "type": "player.vote_received", "schema_version": 1,
                "vote_id": vote_id, "pleasant": pleasant,
            }
            play_at = event.get("play_at")
            if type(play_at) in (int, float) and abs(play_at) <= 1e15 and math.isfinite(play_at):
                message["play_at"] = play_at
            await self.send_json(message)

    async def player_calibration(self, event):
        # Produced only by the authenticated room-admin endpoint.
        if await self._authorized():
            await self.send_json({
                "type": "player.calibration", "schema_version": 1, "slots": event["slots"],
                "quiet": event.get("quiet"),
            })

    async def player_test_output(self, event):
        instance_id = event.get("instance_id")
        channels = event.get("channels")
        if (
            type(instance_id) is str and len(instance_id) == 36
            and type(channels) is list and 1 <= len(channels) <= 64
            and all(type(channel) is int and 0 <= channel <= 32767 for channel in channels)
            and len(set(channels)) == len(channels)
            and await self._authorized()
        ):
            await self.send_json({
                "type": "player.test_output", "schema_version": 1,
                "instance_id": instance_id, "channels": channels,
            })

    async def close(self, code=None, reason=None):
        if not self.close_sent and not self.disconnected:
            self.close_sent = True
            await super().close(code=code, reason=reason)

    async def disconnect(self, close_code):
        self.disconnected = True
