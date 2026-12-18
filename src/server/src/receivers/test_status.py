import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from itertools import count
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from django.conf import settings
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from app.test_player_websocket import socket_connection
from core.models import Manager, Player, Prediction, Sound, SpatialSpeaker, User
from core.spatial_room import PRESENCE_TTL, ReceiverPresence, register_outputs
from dashboard.test_consumers import connection as dashboard_connection
from receivers.models import Receiver, ReceiverStatus
from receivers.status import MAX_REPORTS_PER_SECOND, MAX_STATUS_BYTES, parse_status, record_status

CAPABILITY = [(b"x-cosound-receiver-status-version", b"1")]


@override_settings(
    RECEIVER_LEGACY_TOKENS_ENABLED=True, OPERATOR_DASHBOARD_ENABLED=True,
    ALLOWED_HOSTS=["localhost", "testserver", "room.example"],
    CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}},
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class ReceiverStatusTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(patch("core.player_events.publish_player_changes"))
        self.enterContext(patch("dashboard.events.dashboard_version", side_effect=count(1)))
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=100))
        manager = Manager.objects.create(user=User.objects.create_user(username="manager"), name="Manager")
        self.sound = Sound.objects.create(title="Rain", published=True, embeddings=[0] * 5)
        mix = Prediction.new()
        mix.add_layer(self.sound.pk, 0.5)
        self.player = Player.objects.create(manager=manager, name="Studio", playing=mix)
        self.receiver, self.key = Receiver.provision(player=self.player, name="North Pi")
        self.instance = uuid4()
        register_outputs(self.player.pk, ReceiverPresence(instance_id=self.instance, name="North", channels=[0, 1]))
        self.frame = {
            "type": "player.receiver_status", "schema_version": 1,
            "instance_id": str(self.instance), "software_version": "0.1.0",
            "revision": self.player.playback_sync["revision"],
            "assets": [{"sound_id": self.sound.pk, "state": "ready"}],
            "audible": [], "sent_at": 123.25,
        }
        self.client.force_login(manager.user)
        self.cookie = self.client.cookies[settings.SESSION_COOKIE_NAME].OutputString(attrs=[])

    @asynccontextmanager
    async def connected(self, key=None):
        async with socket_connection(key or self.key, extra_headers=CAPABILITY) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
            ready = json.loads((await socket.receive_output())["text"])
            self.assertEqual(ready["type"], "player.ready")
            if settings.OPERATOR_DASHBOARD_ENABLED:
                self.assertEqual(ready["receiver_status_version"], 1)
            else:
                self.assertNotIn("receiver_status_version", ready)
            yield socket

    async def send(self, socket, **changes):
        await socket.send_input({"type": "websocket.receive", "text": json.dumps({**self.frame, **changes})})

    async def ping(self, socket):
        # A pong is a barrier for the preceding one-way reports.
        probe = {"type": "player.time_ping", "schema_version": 1, "id": 1, "client_send": 42}
        await socket.send_input({"type": "websocket.receive", "text": json.dumps(probe)})
        self.assertEqual(json.loads((await socket.receive_output())["text"])["type"], "player.time_pong")

    @database_sync_to_async
    def receivers(self, player=None):
        response = self.client.get(reverse("dashboard:state", args=[(player or self.player).pk]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.key)
        self.assertNotContains(response, self.player.token)
        self.assertNotContains(response, self.receiver.token_hash)
        return response.json()["room"]["receivers"]

    async def test_socket_through_operator_dashboard_ready_audible_failure(self):
        async with dashboard_connection(self.player, self.cookie) as dashboard, self.connected() as socket:
            self.assertEqual((await dashboard.receive_output())["type"], "websocket.accept")
            for index, (state, audible) in enumerate([("ready", []), ("ready", [self.sound.pk]), ("failed", [])]):
                asset = {"sound_id": self.sound.pk, "state": state}
                if state == "failed":
                    asset["error"] = "conditioning failed"
                await self.send(socket, assets=[asset], audible=audible)
                event = json.loads((await dashboard.receive_output(timeout=2))["text"])
                self.assertEqual(event, {
                    "type": "dashboard.changed", "reason": "receiver_status", "version": index + 1,
                })
                receiver, = await self.receivers()
                self.assertEqual(receiver["name"], self.receiver.name)
                report = receiver["status"]
                self.assertTrue(report["verified"])
                self.assertEqual(report["revision"], self.frame["revision"])
                self.assertEqual(report["assets"], [asset])
                self.assertEqual(report["audible"], audible)
                self.assertEqual(report["software_version"], "0.1.0")
                self.assertGreater(report["expires_at"], report["received_at"])
                self.assertNotIn("sent_at", report)
        row = await ReceiverStatus.objects.aget()
        self.assertEqual(row.receiver_id, self.receiver.pk)
        self.assertEqual(row.player_id, self.player.pk)
        await self.receiver.arefresh_from_db()
        self.assertEqual(self.receiver.instance_id, self.instance)

    async def test_burst_publishes_latest_once_and_heartbeat_only_extends_freshness(self):
        async with dashboard_connection(self.player, self.cookie) as dashboard, self.connected() as socket:
            self.assertEqual((await dashboard.receive_output())["type"], "websocket.accept")
            await self.send(socket, revision=None)
            await self.send(socket)
            await self.send(socket, audible=[self.sound.pk])
            self.assertEqual(json.loads((await dashboard.receive_output())["text"])["reason"], "receiver_status")
            first = await ReceiverStatus.objects.aget()
            self.assertEqual(first.audible, [self.sound.pk])
            await self.send(socket, sent_at=1, audible=[self.sound.pk])
            await self.ping(socket)
            self.assertGreater((await ReceiverStatus.objects.aget()).received_at, first.received_at)
            self.assertTrue(await dashboard.receive_nothing(timeout=0.6))

    async def test_status_rate_drops_excess_without_affecting_clock(self):
        async with self.connected() as socket:
            for i in range(MAX_REPORTS_PER_SECOND + 3):
                await self.send(socket, sent_at=i)
            await self.ping(socket)
            self.assertEqual((await ReceiverStatus.objects.aget()).sent_at, MAX_REPORTS_PER_SECOND - 1)

    async def test_malformed_status_is_dropped_without_binding(self):
        invalid = [
            {"schema_version": True}, {"schema_version": 2}, {"instance_id": "short"},
            {"revision": "not-a-revision"}, {"sent_at": True}, {"sent_at": float("inf")},
            {"sent_at": float("nan")}, {"sent_at": 10**350}, {"player_id": self.player.pk},
            {"receiver_id": self.receiver.pk}, {"verified": True}, {"software_version": self.key},
            {"software_version": "1" * 65}, {"audible": [1, 1]}, {"audible": [False]},
            {"audible": [2**53]}, {"audible": list(range(1, 130))},
            {"assets": self.frame["assets"] * 2},
        ]
        invalid.extend({"assets": [{"sound_id": 1, "state": "ready", **changes}]} for changes in [
            {"sound_id": -1}, {"sound_id": "1"}, {"sound_id": True}, {"state": "unknown"},
            {"error": "unexpected"}, {"state": "failed", "error": "x" * 121}, {"url": "unexpected"},
        ])
        with patch("app.consumers.MAX_REPORTS_PER_SECOND", 100):
            async with self.connected() as socket:
                for changes in invalid:
                    await self.send(socket, **changes)
                await self.ping(socket)
        self.assertFalse(await ReceiverStatus.objects.aexists())
        await self.receiver.arefresh_from_db()
        self.assertIsNone(self.receiver.instance_id)

    async def test_limit_is_in_wire_bytes_and_clock_limit_is_unchanged(self):
        async with self.connected() as socket:
            exact = json.dumps(self.frame).ljust(MAX_STATUS_BYTES)
            await socket.send_input({"type": "websocket.receive", "text": exact})
            await self.ping(socket)
            self.assertTrue(await ReceiverStatus.objects.aexists())
            payload = exact.replace("ready", "ééééé")
            await socket.send_input({"type": "websocket.receive", "text": payload})
            self.assertEqual((await socket.receive_output())["code"], 1008)
        async with self.connected() as socket:
            probe = {"type": "player.time_ping", "schema_version": 1, "id": 1, "client_send": 42}
            await socket.send_input({"type": "websocket.receive", "text": json.dumps(probe).ljust(513)})
            self.assertEqual((await socket.receive_output())["code"], 1008)

    async def test_legacy_unverified_and_cannot_overwrite_bound_status(self):
        async with self.connected(self.player.token) as legacy, self.connected() as socket:
            await self.send(legacy, assets=[{"sound_id": self.sound.pk, "state": "failed", "error": self.key}])
            await self.ping(legacy)
            receiver, = await self.receivers()
            self.assertFalse(receiver["status"]["verified"])
            row = await ReceiverStatus.objects.aget()
            self.assertIsNone(row.receiver_id)
            self.assertEqual(row.assets[0]["error"], "preparation failed")
            await self.send(socket)
            await self.ping(socket)
            await self.send(legacy, audible=[self.sound.pk])
            await self.ping(legacy)
            await row.arefresh_from_db()
            self.assertEqual(row.receiver_id, self.receiver.pk)
            self.assertEqual(row.audible, [])

    @skipUnlessDBFeature("has_select_for_update")
    def test_competing_first_reports_prefer_the_bound_credential(self):
        start = Barrier(2, timeout=5)

        def report(receiver):
            frame = parse_status(self.frame)
            start.wait()
            return async_to_sync(record_status)(self.player, receiver, frame)

        with ThreadPoolExecutor(max_workers=2) as pool:
            verified, legacy = pool.map(report, [self.receiver, None])
        self.assertTrue(verified)
        self.assertIsNotNone(legacy)
        self.assertEqual(ReceiverStatus.objects.get().receiver_id, self.receiver.pk)

    async def test_other_instance_and_revocation(self):
        await Receiver.objects.filter(pk=self.receiver.pk).aupdate(instance_id=self.instance)
        async with self.connected() as socket:
            await self.send(socket, instance_id=str(uuid4()))
            await self.ping(socket)
            self.assertFalse(await ReceiverStatus.objects.aexists())
            await self.send(socket)
            await self.ping(socket)
            await Receiver.objects.filter(pk=self.receiver.pk).aupdate(revoked_at=timezone.now())
            await self.send(socket, audible=[self.sound.pk])
            self.assertEqual((await socket.receive_output())["code"], 4401)
        self.assertEqual((await ReceiverStatus.objects.aget()).audible, [])
        receiver, = await self.receivers()
        self.assertIsNone(receiver["status"])

    async def test_legacy_cutover_hides_report_and_blocks_further_writes(self):
        async with self.connected(self.player.token) as socket:
            await self.send(socket)
            await self.ping(socket)
            with self.settings(RECEIVER_LEGACY_TOKENS_ENABLED=False):
                await self.send(socket, audible=[self.sound.pk])
                self.assertEqual((await socket.receive_output())["code"], 4401)
                receiver, = await self.receivers()
                self.assertIsNone(receiver["status"])

    @override_settings(OPERATOR_DASHBOARD_ENABLED=False)
    async def test_disabled_does_not_advertise_or_store(self):
        async with self.connected() as socket:
            await self.send(socket)
            await self.ping(socket)
        self.assertFalse(await ReceiverStatus.objects.aexists())

    async def test_older_receivers_keep_their_handshake_and_send_only_probes(self):
        async with socket_connection(self.key) as socket:
            self.assertEqual((await socket.receive_output())["type"], "websocket.accept")
            self.assertJSONEqual((await socket.receive_output())["text"], {
                "type": "player.ready", "schema_version": 1, "sync_version": 1,
            })
            await self.ping(socket)
        receiver, = await self.receivers()
        self.assertIsNone(receiver["status"])

    async def test_both_presence_and_report_must_be_fresh_by_server_time(self):
        receiver, = await self.receivers()
        self.assertIsNone(receiver["status"])
        async with self.connected() as socket:
            await self.send(socket, sent_at=1, audible=[self.sound.pk])
            await self.ping(socket)
            cutoff = timezone.now() - PRESENCE_TTL - timedelta(seconds=1)
            await ReceiverStatus.objects.aupdate(received_at=cutoff)
            receiver, = await self.receivers()
            self.assertTrue(receiver["online"])
            self.assertTrue(receiver["expired"])
            self.assertIsNone(receiver["status"])
            await self.send(socket, sent_at=1, audible=[self.sound.pk])
            await self.ping(socket)
            receiver, = await self.receivers()
            self.assertEqual(receiver["status"]["audible"], [self.sound.pk])
            await SpatialSpeaker.objects.aupdate(last_seen=cutoff)
            receiver, = await self.receivers()
            self.assertFalse(receiver["online"])
            self.assertIsNone(receiver["status"])

    async def test_same_installation_in_different_player_is_isolated(self):
        other = await Player.objects.acreate(name="Other", manager_id=self.player.manager_id)
        await database_sync_to_async(register_outputs)(
            other.pk, ReceiverPresence(instance_id=self.instance, name="East", channels=[0]),
        )
        async with self.connected() as socket:
            await self.send(socket)
            await self.ping(socket)
            receiver, = await self.receivers(other)
            self.assertIsNone(receiver["status"])
        async with self.connected(other.token) as legacy:
            await self.send(legacy)
            await self.ping(legacy)
        self.assertEqual(await ReceiverStatus.objects.acount(), 2)
        receiver, = await self.receivers(other)
        self.assertFalse(receiver["status"]["verified"])
        receiver, = await self.receivers()
        self.assertTrue(receiver["status"]["verified"])

    def test_shell_contains_report_templates_and_tab_slots(self):
        for tab, slot in [("playing", "data-receiver-status"), ("system", "data-receiver-details"), ("library", "data-receiver-details")]:
            page = self.client.get(reverse(f"dashboard:{tab}", args=[self.player.pk]))
            self.assertContains(page, slot)
            self.assertContains(page, "data-playback-reports")
            self.assertContains(page, "data-receiver-row")
            self.assertNotContains(page, self.key)
