import asyncio
import os
import subprocess
import sys
import unittest
from threading import current_thread
from types import SimpleNamespace
from unittest.mock import patch

from app import receiver
from app.headless import HeadlessReceiver

SRC_DIR = os.path.join(os.path.dirname(__file__), "..", "src")


class FakePlayer:
    def __init__(self):
        self.fs = 48_000
        self.master_gain = 0.7
        self.queued = []
        self.queue_threads = []

    def set_track_reverb(self, descriptor, *, enabled=True):
        pass

    def queue_sound(self, path, gain, sound_id=None):
        self.queued.append((path, gain))
        self.queue_threads.append(current_thread().name)

    def dequeue_cosound(self):
        pass

    def play_vote_chime(self):
        pass


class QuietReceiver(HeadlessReceiver):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.lines = []

    def log(self, message):
        self.lines.append(str(message))


async def _connected_then_idle(api_key, on_change, on_status, **_):
    on_status("Connected")
    await asyncio.Event().wait()


class HeadlessReceiverTests(unittest.TestCase):
    def test_textual_is_never_imported(self):
        code = (
            "import sys, app.headless, app.receiver;"
            "loaded = sorted(m for m in sys.modules if m.split('.')[0] == 'textual');"
            "sys.exit(f'textual imported: {loaded}' if loaded else 0)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=SRC_DIR, capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": SRC_DIR},
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_first_refresh_plays_layers_from_the_refresh_thread(self):
        info = {"name": "Bench", "layers": [{"sound_id": 1, "gain": 0.5, "title": "Rain"}]}
        player = FakePlayer()
        app = QuietReceiver("key", {"1": "/conditioned/1.wav"}, player)
        applied_on = []

        def show_new_cosound(layers, previous_gains):
            applied_on.append(current_thread().name)
            HeadlessReceiver._show_new_cosound(app, layers, previous_gains)
            app.stop()

        app._show_new_cosound = show_new_cosound
        with (
            patch.object(receiver, "get_player_info", return_value=info),
            patch.object(receiver, "watch_player_changes", _connected_then_idle),
            patch.object(receiver.random, "uniform", return_value=3600),
        ):
            code = asyncio.run(asyncio.wait_for(app.run_async(), 5))

        self.assertEqual(code, 0)
        self.assertEqual(player.queued, [("/conditioned/1.wav", 0.5)])
        self.assertEqual(player.queue_threads, ["refresh"])
        self.assertEqual(applied_on, [current_thread().name])
        self.assertEqual(app.player_info, info)
        self.assertIn("Now playing 1 layer(s): Rain @ 0.50", app.lines)
        self.assertIn("Live updates: Connected", app.lines)

    def test_empty_startup_manifest_prepares_only_the_requested_layer(self):
        info = {"name": "Bench", "layers": [{"sound_id": 2, "gain": 0.5}]}
        player = FakePlayer()
        app = QuietReceiver("key", {}, player)

        def stop_after_first_mix(*_):
            app.stop()

        app._show_new_cosound = stop_after_first_mix
        with (
            patch.object(receiver, "get_player_info", return_value=info),
            patch.object(receiver, "get_latest_manifest", return_value={"1": "unused", "2": "selected", "3": "unused"}),
            patch.object(receiver, "get_sound", return_value="/assets/2") as download,
            patch.object(receiver, "condition_manifest", return_value={"2": "/conditioned/2.wav"}) as condition,
            patch.object(receiver, "watch_player_changes", _connected_then_idle),
            patch.object(receiver.random, "uniform", return_value=3600),
        ):
            code = asyncio.run(asyncio.wait_for(app.run_async(), 5))

        self.assertEqual(code, 0)
        self.assertEqual(player.queued, [("/conditioned/2.wav", 0.5)])
        download.assert_called_once_with("2", "selected")
        self.assertEqual(condition.call_args.args[0], {"2": "/assets/2"})

    def test_device_clock_is_re_anchored_while_running(self):
        # Synchronized playback is silent until the player re-reads its stream
        # clock, which happens in get_sync_status. The TUI's meter timer called
        # it; headless must too, or a receiver plays silence (seen on a Pi 3).
        from app.sync import ServerClock

        player = FakePlayer()
        player.clock = ServerClock()
        polls = []

        def get_sync_status():
            polls.append(1)
            if len(polls) >= 3:
                app.stop()
            return {"timeline_active": True, "clock_ready": len(polls) > 1,
                    "dac_timing_available": len(polls) > 1}

        player.get_sync_status = get_sync_status
        app = QuietReceiver("key", {}, player)
        with (
            patch.object(receiver, "get_player_info", return_value={"layers": []}),
            patch.object(receiver, "watch_player_changes", _connected_then_idle),
            patch.object(receiver.random, "uniform", return_value=3600),
            patch("app.headless.TIMING_INTERVAL", 0.01),
        ):
            code = asyncio.run(asyncio.wait_for(app.run_async(), 5))

        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(polls), 3)
        self.assertIn("Synchronized timing: syncing clock…", app.lines)
        self.assertIn("Synchronized timing: timing active", app.lines)

    def test_refresh_worker_crash_stops_with_failure_code(self):
        app = QuietReceiver("key", {}, FakePlayer())
        with (
            patch.object(app, "_run_refresh_loop", side_effect=RuntimeError("boom")),
            patch.object(receiver, "watch_player_changes", _connected_then_idle),
            patch.object(receiver.random, "uniform", return_value=3600),
        ):
            code = asyncio.run(asyncio.wait_for(app.run_async(), 5))
        self.assertEqual(code, 1)
        self.assertTrue(any("Refresh worker failed" in line for line in app.lines))

    def test_interval_repeats_until_stopped_and_timer_fires_once(self):
        async def scenario():
            app = QuietReceiver("key", {}, FakePlayer())
            app._loop = asyncio.get_running_loop()
            ticks, once = [], []
            interval = app.set_interval(0.01, lambda: ticks.append(1))
            app.set_timer(0.01, lambda: once.append(1))
            await asyncio.sleep(0.065)
            interval.stop()
            seen = len(ticks)
            await asyncio.sleep(0.03)
            return seen, len(ticks), len(once)

        seen, after_stop, once = asyncio.run(scenario())
        self.assertGreaterEqual(seen, 3)
        self.assertEqual(after_stop, seen)
        self.assertEqual(once, 1)

    def test_call_from_thread_refuses_the_loop_thread(self):
        async def scenario():
            app = QuietReceiver("key", {}, FakePlayer())
            app._loop = asyncio.get_running_loop()
            app._loop_thread = __import__("threading").get_ident()
            with self.assertRaises(RuntimeError):
                app.call_from_thread(lambda: None)
            return await asyncio.to_thread(app.call_from_thread, lambda x: x * 2, 21)

        self.assertEqual(asyncio.run(scenario()), 42)


class HeadlessStartupTests(unittest.TestCase):
    def test_on_demand_startup_skips_eager_preload(self):
        import main

        device = SimpleNamespace(name="Pi", channels=2, samplerate=48000, channels_assumed=False)
        player = FakePlayer()
        player.device_obj = device
        player.layout = SimpleNamespace(describe=lambda: "stereo")
        with (
            patch.object(main, "detect_output", return_value=device),
            patch.object(main, "SoundDevicePlayer", return_value=player),
            patch.object(main, "speaker_presence", side_effect=OSError),
            patch.object(main, "setup") as preload,
            patch.object(main.gc, "freeze"),
            patch("app.headless.run_headless") as run,
        ):
            main.main(token="fixture", headless=True, on_demand_assets=True)

        preload.assert_not_called()
        run.assert_called_once_with("fixture", {}, player, None)

    def test_missing_token_exits_instead_of_prompting(self):
        import main

        env = {k: v for k, v in os.environ.items() if k != "COSOUND_API_KEY"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(main, "read_saved_api_key", return_value=None),
            patch("builtins.input", side_effect=AssertionError("prompted")),
            self.assertRaises(SystemExit) as stopped,
        ):
            main.main(headless=True)
        self.assertIn("COSOUND_API_KEY", str(stopped.exception))


if __name__ == "__main__":
    unittest.main()
