import json
import secrets
from unittest.mock import patch

from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from app.test_player_websocket import socket_connection
from core.models import Manager, Player, User
from core.player_events import mix_credential_tag, player_group_name
from receivers.models import LegacyTokenUse, Receiver


@override_settings(
    RECEIVER_LEGACY_TOKENS_ENABLED=True,
    ALLOWED_HOSTS=["localhost"],
    CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
)
class ReceiverSocketTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(patch("core.player_events.publish_player_changes"))
        manager = Manager.objects.create(user=User.objects.create_user(username="manager"), name="Manager")
        self.player = Player.objects.create(manager=manager, name="Studio")
        self.receiver, self.key = Receiver.provision(player=self.player, name="North Pi")
        self.group = player_group_name(self.player.pk)

    async def assert_ready(self, socket):
        self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
        self.assertJSONEqual((await socket.receive_output())["text"], {
            "type": "player.ready", "schema_version": 1, "sync_version": 1,
        })

    async def assert_denied(self, socket):
        self.assertEqual(await socket.receive_output(), {"type": "websocket.close", "code": 4401})

    @override_settings(RECEIVER_LEGACY_TOKENS_ENABLED=False)
    async def test_tagged_mix_survives_vote_key_rotation_and_rechecks_receiver(self):
        headers = [(b"x-cosound-mix-version", b"1")]
        wire = json.dumps({"type": "player.changed", "schema_version": 1, "mix": {"layers": []}})

        async def send_mix(vote_key):
            await get_channel_layer().group_send(self.group, {
                "type": "player.changed", "player_id": self.player.pk, "mix_wire": wire,
                "credential_tag": mix_credential_tag(self.player.pk, vote_key),
            })

        async with socket_connection(self.key, extra_headers=headers) as socket:
            await self.assert_ready(socket)
            await send_mix(self.player.token)
            self.assertEqual((await socket.receive_output())["text"], wire)
            replacement = secrets.token_hex(32)
            await Player.objects.filter(pk=self.player.pk).aupdate(token=replacement)
            await send_mix(self.player.token)
            self.assertTrue(await socket.receive_nothing(timeout=0.05))
            await send_mix(replacement)
            self.assertEqual((await socket.receive_output())["text"], wire)
            await Receiver.objects.filter(pk=self.receiver.pk).aupdate(revoked_at=timezone.now())
            await send_mix(replacement)
            await self.assert_denied(socket)
        self.assertFalse(await LegacyTokenUse.objects.aexists())

    async def test_idle_recheck_closes_revoked_socket_and_denies_reconnect(self):
        with patch("app.consumers.SUBSCRIPTION_REFRESH_SECONDS", 0.03):
            async with socket_connection(self.key) as socket:
                await self.assert_ready(socket)
                await self.receiver.arefresh_from_db()
                self.assertIsNotNone(self.receiver.last_seen_at)
                # Bypass the immediate invalidation to exercise timer-only revocation.
                await Receiver.objects.filter(pk=self.receiver.pk).aupdate(revoked_at=timezone.now())
                await self.assert_denied(socket)
        async with socket_connection(self.key) as socket:
            await self.assert_denied(socket)

    async def test_cutover_closes_legacy_socket_and_denies_new_legacy_connections(self):
        with patch("app.consumers.SUBSCRIPTION_REFRESH_SECONDS", 0.03):
            async with socket_connection(self.player.token) as socket:
                await self.assert_ready(socket)
                self.assertTrue(await LegacyTokenUse.objects.filter(player=self.player).aexists())
                with self.settings(RECEIVER_LEGACY_TOKENS_ENABLED=False):
                    await self.assert_denied(socket)
                    async with socket_connection(self.player.token) as reconnect:
                        await self.assert_denied(reconnect)

    async def test_revoke_one_receiver_preserves_the_other_subscription(self):
        other, other_key = await database_sync_to_async(Receiver.provision)(player=self.player, name="South Pi")
        async with socket_connection(self.key) as first, socket_connection(other_key) as second:
            await self.assert_ready(first)
            await self.assert_ready(second)
            await database_sync_to_async(self.receiver.revoke)()
            await get_channel_layer().group_send(self.group, {"type": "player.changed"})
            await self.assert_denied(first)
            self.assertJSONEqual((await second.receive_output())["text"], {
                "type": "player.changed", "schema_version": 1,
            })
            await other.arefresh_from_db()
            self.assertIsNone(other.revoked_at)

    async def test_transport_error_log_omits_token(self):
        with patch("app.consumers.PlayerConsumer._subscribe", side_effect=OSError("offline")):
            with self.assertLogs("app.consumers", "WARNING") as logs:
                async with socket_connection(self.key) as socket:
                    self.assertEqual((await socket.receive_output())["code"], 1013)
        self.assertFalse(any(self.key in line for line in logs.output))
