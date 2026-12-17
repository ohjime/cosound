"""Read-only, per-player invalidations for signed-in operators."""

import asyncio
import logging
from contextlib import suppress
from importlib import import_module

from channels.auth import get_user
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from redis.exceptions import RedisError

from core.models import Player

from .events import dashboard_group_name
from .permissions import can_operate

logger = logging.getLogger(__name__)
SUBSCRIPTION_REFRESH_SECONDS = 60
CHANNEL_TIMEOUT_SECONDS = 3


@database_sync_to_async
def _authorized(user, player_id):
    if not settings.OPERATOR_DASHBOARD_ENABLED or not user.is_authenticated:
        return False
    players = Player.objects.select_related("manager").only("pk", "manager__user_id")
    player = players.filter(pk=player_id).first()
    return player is not None and can_operate(user, player)


class DashboardConsumer(AsyncJsonWebsocketConsumer):
    async def __call__(self, scope, receive, send):
        self.group = None
        self.maintenance = None
        self.closed = False
        try:
            await super().__call__(scope, receive, send)
        except (RedisError, TimeoutError):
            logger.warning("Dashboard transport unavailable", exc_info=True)
            await self.close(code=1013)
        finally:
            # Redis receive errors can end the consumer without a disconnect.
            if self.maintenance:
                self.maintenance.cancel()
                with suppress(asyncio.CancelledError):
                    await self.maintenance
            if self.group:
                try:
                    async with asyncio.timeout(CHANNEL_TIMEOUT_SECONDS):
                        await self.channel_layer.group_discard(self.group, self.channel_name)
                except (RedisError, TimeoutError):
                    logger.warning("Dashboard unsubscribe failed", exc_info=True)

    async def connect(self):
        self.player_id = self.scope["url_route"]["kwargs"]["player_id"]
        if not await _authorized(self.scope["user"], self.player_id):
            await self.close(code=4403)
            return
        self.group = dashboard_group_name(self.player_id)
        # The browser fetches state on open, so subscribe before acknowledging.
        await self._subscribe()
        await self.accept()
        self.maintenance = asyncio.create_task(self._renew())

    async def _subscribe(self):
        async with asyncio.timeout(CHANNEL_TIMEOUT_SECONDS):
            await self.channel_layer.group_add(self.group, self.channel_name)

    async def _renew(self):
        try:
            while not self.closed:
                await asyncio.sleep(SUBSCRIPTION_REFRESH_SECONDS)
                # The session on scope caches its original data. Reload it so
                # logout and session expiry also revoke an idle connection.
                store = import_module(settings.SESSION_ENGINE).SessionStore
                user = await get_user({"session": store(self.scope["session"].session_key)})
                if user.pk != self.scope["user"].pk or not await _authorized(user, self.player_id):
                    await self.close(code=4403)
                    return
                await self._subscribe()
        except Exception:
            logger.warning("Dashboard subscription interrupted", exc_info=True)
            await self.close(code=1013)

    async def dashboard_changed(self, event):
        if not self.closed and settings.OPERATOR_DASHBOARD_ENABLED:
            await self.send_json({
                "type": "dashboard.changed",
                "version": event["version"],
                "reason": event["reason"],
            })

    async def receive(self, text_data=None, bytes_data=None):
        await self.close(code=1008)

    async def close(self, code=None, reason=None):
        if not self.closed:
            self.closed = True
            await super().close(code=code, reason=reason)

    async def disconnect(self, code):
        self.closed = True
