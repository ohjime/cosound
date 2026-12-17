"""Exercise progress, socket negotiation and heartbeat timing without a DAC."""

import asyncio
import json
import secrets
from time import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from websockets.asyncio.server import serve

from app import live, receiver
from app.status import SOFTWARE_VERSION, StatusReporter
from app.sync import ServerClock


def mix(*ids):
    return {
        "layers": [{"sound_id": key, "gain": 1} for key in ids],
        "playback_sync": {
            "version": 1, "revision": str(uuid4()), "epoch": 1_000,
            "effective_at": 1_010, "fade_seconds": 0,
        },
    }


def make_receiver():
    app = receiver.ReceiverCore()
    player = Mock()
    player.get_audible.return_value = (None, set())
    player.schedule_cosound.return_value = ()
    app._init_receiver(secrets.token_urlsafe(32), {}, player, {"instance_id": str(uuid4())})
    app.call_from_thread = lambda func, *args: func(*args)
    app.log = Mock()
    return app


class ReceiverStatusTests(unittest.TestCase):
    def test_change_detection_and_heartbeat_keep_playback_separate_from_preparation(self):
        app = make_receiver()
        reporter = StatusReporter(app._receiver_status)
        info = mix(1, 2)
        revision = info["playback_sync"]["revision"]

        def download(*args):
            self.assertEqual([a["state"] for a in app._receiver_status()["assets"]],
                             ["downloading", "downloading"])
            return "local"

        def condition(*args, **kwargs):
            self.assertEqual([a["state"] for a in app._receiver_status()["assets"]],
                             ["conditioning", "conditioning"])
            return {"1": "one.wav", "2": "two.wav"}

        with (patch.object(receiver, "get_latest_manifest", return_value={"1": "one", "2": "two"}),
              patch.object(receiver, "get_sound", side_effect=download),
              patch.object(receiver, "condition_manifest", side_effect=condition)):
            app._run_refresh(info)
        with patch("app.status.time", return_value=1_700_000_000.5):
            self.assertEqual(json.loads(reporter.poll(0)), {
                "type": "player.receiver_status", "schema_version": 1,
                "software_version": SOFTWARE_VERSION, "sent_at": 1_700_000_000.5,
                "instance_id": app.presence["instance_id"], "revision": None,
                "assets": [{"sound_id": 1, "state": "ready"}, {"sound_id": 2, "state": "ready"}],
                "audible": [],
            })
        self.assertIsNone(reporter.poll(0.25))
        app.player.get_audible.return_value = (revision, {2, 1})
        self.assertIsNone(reporter.poll(0.3))
        self.assertEqual(json.loads(reporter.poll(0.5))["audible"], [1, 2])
        self.assertIsNone(reporter.poll(10.45))
        self.assertEqual(json.loads(reporter.poll(10.5))["revision"], revision)
        # Same layers and levels, different applied revision.
        app.player.get_audible.return_value = (str(uuid4()), {1, 2})
        self.assertIsNotNone(reporter.poll(10.75))
        self.assertIsNotNone(StatusReporter(app._receiver_status).poll(10.8))

    def test_failed_preparation_does_not_claim_new_revision_or_send_exception_details(self):
        app = make_receiver()
        old = str(uuid4())
        app.player.get_audible.return_value = (old, {3})
        info = mix(1, 2)
        with (patch.object(receiver, "get_latest_manifest", return_value={"1": "one", "2": "two"}),
              patch.object(receiver, "get_sound", side_effect=[OSError("private URL"), "two"]),
              patch.object(receiver, "condition_manifest", side_effect=ValueError("private path")),
              self.assertRaises(RuntimeError)):
            app._run_refresh(info)
        self.assertEqual(app._receiver_status(), {
            "instance_id": app.presence["instance_id"], "revision": old, "audible": [3],
            "assets": [
                {"sound_id": 1, "state": "failed", "error": "download failed"},
                {"sound_id": 2, "state": "failed", "error": "conditioning failed"},
            ],
        })
        app.manifest.update({"1": "one.wav", "2": "two.wav"})
        app.player.schedule_cosound.return_value = ("2",)
        app._run_refresh(info)
        self.assertEqual(app._receiver_status()["assets"], [
            {"sound_id": 1, "state": "ready"},
            {"sound_id": 2, "state": "failed", "error": "audio load failed"},
        ])
        app.player.schedule_cosound.return_value = ()
        app._run_refresh(info)
        self.assertEqual(app._receiver_status()["assets"][1], {"sound_id": 2, "state": "ready"})

    def test_manifest_error_and_many_failures_stay_bounded(self):
        app = make_receiver()
        ids = list(range(10**15, 10**15 + 150))
        with (patch.object(receiver, "get_latest_manifest", side_effect=OSError("offline")),
              self.assertRaises(OSError)):
            app._run_refresh(mix(*ids))
        app.player.get_audible.return_value = (str(uuid4()), set(ids))
        wire = StatusReporter(app._receiver_status).poll(0)
        self.assertLessEqual(len(wire.encode()), 8192)
        self.assertEqual(json.loads(wire)["audible"], ids[:128])
        self.assertEqual(json.loads(wire)["assets"][0]["error"], "manifest unavailable")


class StatusSocketTests(unittest.IsolatedAsyncioTestCase):
    async def test_older_servers_receive_nothing(self):
        snapshot = Mock()
        for capability in (None, True, 2):
            ready = {"type": "player.ready", "schema_version": 1}
            if capability is not None:
                ready["receiver_status_version"] = capability

            class Socket:
                async def recv(self):
                    return json.dumps(ready)

                async def __aiter__(self):
                    yield json.dumps({"type": "player.changed", "schema_version": 1})

            refresh = Mock()
            await live._receive_changes(Socket(), refresh, Mock(), receiver_status=snapshot)
            self.assertEqual(refresh.call_count, 2)
            snapshot.assert_not_called()

    async def test_clock_probes_continue_through_bad_status_sample(self):
        app = make_receiver()
        clock = ServerClock()
        messages = asyncio.Queue()
        messages.put_nowait(json.dumps({
            "type": "player.ready", "schema_version": 1,
            "sync_version": 1, "receiver_status_version": 1,
        }))
        reports = asyncio.Queue()

        class Socket:
            async def recv(self):
                return await messages.get()

            async def send(self, message):
                frame = json.loads(message)
                if frame["type"] == "player.time_ping":
                    messages.put_nowait(json.dumps({
                        **frame, "type": "player.time_pong",
                        "server_receive": time(), "server_send": time(),
                    }))
                else:
                    reports.put_nowait(frame)

        sample = Mock(side_effect=[ValueError("bad sample"), app._receiver_status()])
        with patch.object(live, "INITIAL_CLOCK_INTERVAL", 0.01):
            task = asyncio.create_task(live._receive_changes(
                Socket(), Mock(), Mock(), clock=clock, receiver_status=sample,
            ))
            try:
                report = await asyncio.wait_for(reports.get(), 2)
                self.assertEqual(report["type"], "player.receiver_status")
                self.assertTrue(clock.ready)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_socket_status_and_refresh_share_an_idle_connection(self):
        app = make_receiver()
        app.refresh_cosound = Mock()
        app.manifest["1"] = "one.wav"
        info = mix(1)
        app._run_refresh(info)
        incoming = asyncio.Queue()

        async def handler(socket):
            await incoming.put(socket.request.headers.get("X-CoSound-Receiver-Status-Version"))
            await socket.send(json.dumps({
                "type": "player.ready", "schema_version": 1, "receiver_status_version": 1,
            }))
            async for message in socket:
                await incoming.put(json.loads(message))
                await socket.send(json.dumps({"type": "player.changed", "schema_version": 1}))

        async with serve(handler, "127.0.0.1", 0) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/player/"
            with patch.dict(live.os.environ, {"COSOUND_WS_URL": url}):
                task = asyncio.create_task(app._watch_live_updates_loop())
                try:
                    async with asyncio.timeout(3):
                        self.assertEqual(await incoming.get(), "1")
                        self.assertEqual((await incoming.get())["audible"], [])
                        app.player.get_audible.return_value = (info["playback_sync"]["revision"], {1})
                        self.assertEqual((await incoming.get())["audible"], [1])
                        self.assertGreaterEqual(app.refresh_cosound.call_count, 2)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
