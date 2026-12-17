import json
from contextlib import asynccontextmanager
from itertools import count
from unittest.mock import patch

from asgiref.testing import ApplicationCommunicator
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse

from config.asgi import application
from core.models import Manager, Player, Prediction, Sound, User
from dashboard.events import dashboard_group_name


@asynccontextmanager
async def connection(player, cookie=None, *, origin="https://room.example", host="room.example", extra=()):
    headers = [(b"host", host.encode()), *extra]
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    if cookie:
        headers.append((b"cookie", cookie.encode()))
    socket = ApplicationCommunicator(application, {
        "type": "websocket",
        "path": reverse("dashboard-socket", urlconf="dashboard.routing", kwargs={"player_id": player.pk}),
        "headers": headers,
    })
    await socket.send_input({"type": "websocket.connect"})
    try:
        yield socket
    finally:
        await socket.send_input({"type": "websocket.disconnect", "code": 1000})
        await socket.wait()


@override_settings(
    OPERATOR_DASHBOARD_ENABLED=True,
    ALLOWED_HOSTS=["testserver", ".room.example"],
    CSRF_TRUSTED_ORIGINS=["https://*.studio.example:8443"],
    CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
)
class DashboardSocketTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(patch("dashboard.events.dashboard_version", side_effect=count(1)))
        user = User.objects.create_user(username="manager", email="manager@example.org")
        manager = Manager.objects.create(name="Manager", user=user)
        self.player = Player.objects.create(name="Hall", manager=manager)
        other = User.objects.create_user(username="other", email="other@example.org")
        self.other = Player.objects.create(name="Garden", manager=Manager.objects.create(name="Other", user=other))
        self.client.force_login(user)
        self.cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].OutputString(attrs=[])

    async def assert_denied(self, *args, **kwargs):
        async with connection(*args, **kwargs) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.close")

    async def test_requires_session_operator_and_flag(self):
        await self.assert_denied(self.player)
        await self.assert_denied(self.other, self.cookie)
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            await self.assert_denied(self.player, self.cookie)

    async def test_origin_is_explicit_even_with_wildcard_hosts(self):
        for origin, host in (
            (None, "room.example"),
            ("null", "room.example"),
            ("http://room.example", "room.example"),
            ("https://room.example.evil", "room.example.evil"),
            ("https://evil.example", "room.example"),
            ("https://other.room.example", "room.example"),
            ("https://player.studio.example:8444", "player.studio.example:8444"),
        ):
            with self.subTest(origin=origin):
                await self.assert_denied(self.player, self.cookie, origin=origin, host=host)
        await self.assert_denied(self.player, self.cookie, extra=[(b"origin", b"https://evil.example")])
        with override_settings(ALLOWED_HOSTS=["*"]):
            await self.assert_denied(self.player, self.cookie, origin="https://evil.example", host="evil.example")

    async def test_trusted_origin_and_local_debug(self):
        async with connection(
            self.player, self.cookie, origin="https://player.studio.example:8443", host="player.studio.example:8443",
        ) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
        with override_settings(DEBUG=True):
            async with connection(self.player, self.cookie, origin="http://localhost:8000", host="localhost:8000") as socket:
                self.assertEqual((await socket.receive_output())["type"], "websocket.accept")

    async def test_only_own_committed_mix_invalidations_from_update_and_admin(self):
        admin = await User.objects.acreate_superuser(username="admin", email="admin@example.org")
        editor = Client()
        await database_sync_to_async(editor.force_login)(admin)
        sound = await Sound.objects.acreate(title="Rain", published=True, embeddings=[0.0] * 5)
        playing = Prediction.new()
        playing.add_layer(sound.pk, 0.5)
        async with connection(self.player, self.cookie) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
            await database_sync_to_async(self.other.update)(playing)
            self.assertTrue(await socket.receive_nothing(timeout=0.05))
            await database_sync_to_async(self.player.update)(playing)
            first = json.loads((await socket.receive_output())["text"])
            self.assertEqual(set(first), {"type", "version", "reason"})
            self.assertEqual(first["type"], "dashboard.changed")
            self.assertEqual(first["reason"], "mix")
            result = await database_sync_to_async(editor.post)(
                reverse("admin:core_player_change", args=[self.player.pk]),
                {
                    "name": self.player.name, "manager": self.player.manager_id,
                    "program": self.player.program_id, "sleeping": "on",
                    "mix_transition_seconds": self.player.mix_transition_seconds,
                    "state_refresh_interval_seconds": 30,
                },
            )
            self.assertEqual(result.status_code, 302)
            await self.player.arefresh_from_db()
            self.assertFalse(self.player.playing.layers)
            second = json.loads((await socket.receive_output())["text"])
            self.assertGreater(second["version"], first["version"])
            self.assertEqual(second, {**first, "version": second["version"]})
        self.assertFalse(get_channel_layer().groups.get(dashboard_group_name(self.player.pk)))

    async def test_no_commands(self):
        async with connection(self.player, self.cookie) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
            await socket.send_input({"type": "websocket.receive", "text": '{"type":"subscribe"}'})
            self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 1008})

    async def test_idle_session_is_reloaded_after_logout(self):
        with patch("dashboard.consumers.SUBSCRIPTION_REFRESH_SECONDS", 0.02):
            async with connection(self.player, self.cookie) as socket:
                self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
                await database_sync_to_async(self.client.logout)()
                self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4403})

    async def test_idle_permission_is_rechecked(self):
        with patch("dashboard.consumers.SUBSCRIPTION_REFRESH_SECONDS", 0.02):
            async with connection(self.player, self.cookie) as socket:
                self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
                await Player.objects.filter(pk=self.player.pk).aupdate(manager_id=self.other.manager_id)
                self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4403})
