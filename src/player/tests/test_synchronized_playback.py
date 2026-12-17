"""Exercise independent audio devices without opening physical speakers."""

import unittest
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from app.devices import OutputDevice
from app.spatial import make_renderer
from app.player import (
    LOCAL_ENTRY_FADE_SECONDS,
    RESUME_GAP_SECONDS,
    SoundDevicePlayer,
)
from app.playback import CORRECTION_SLEW_SECONDS, MAX_CORRECTION, PlaybackPlan, loop_chunk


def timeline(revision="one", at=1010.0, previous=None, fade=8.0):
    return {"version": 1, "revision": revision, "epoch": 1010.0,
            "effective_at": at, "fade_seconds": fade,
            "previous_layers": previous or []}


class SynchronizedPlaybackTests(unittest.TestCase):
    def player(self, fs=48000, anchor=(0.0, 0.0)):
        device = OutputDevice(None, "Test", 1, fs, "Test")
        with patch("app.player.detect_output", return_value=device), patch("app.player.sd.OutputStream") as stream:
            stream.return_value.time = 100.0
            player = SoundDevicePlayer(reverb_amount=0, master_gain=1)
        player.clock = SimpleNamespace(ready=True, server_time=lambda value=None: 1000 + (value or 0))
        player._audio_clock_anchor = anchor
        player._dac_timing_available = True
        # Observe the actual mixed source without a room's reverb or filtering.
        player.renderer = Mock(rotation_deg_per_s=0)
        player.renderer.render.side_effect = lambda sources, frames: (
            sum((src["signal"] for src in sources), np.zeros((frames, 1), np.float32)),
            np.zeros(frames, np.float32),
        )
        player.reverb.process = lambda send, **_: np.zeros((len(send), 1), np.float32)
        return player

    def install(self, player, descriptor=None, gain=1, data=None, settle=True):
        if data is None:
            data = np.ones((48000, 1), np.float32) * 0.5
        with patch("app.player.sf.read", return_value=(data, 48000)):
            player.schedule_cosound({"1": "one.wav"}, [{"sound_id": 1, "gain": gain}], descriptor or timeline())
        if settle:
            # Isolate shared-timeline levels even for late starts. Use
            # `settle=False` to exercise the receiver's actual entry behavior.
            for track in player.active_tracks.values():
                track["entry_fade"] = 0.0

    def render(self, player, server_time, frames=128, latency=0.04):
        stream_anchor, local_anchor = player._audio_clock_anchor
        dac = server_time - 1000 + stream_anchor - local_anchor
        timing = SimpleNamespace(currentTime=dac - latency, outputBufferDacTime=dac)
        output = np.empty((frames, 1), np.float32)
        player._audio_callback(output, frames, timing, None)
        return output[:, 0]

    def test_status_requires_live_output_and_the_effective_revision(self):
        player = self.player()
        now = 1009.0
        player.clock.server_time = lambda stamp=None: now if stamp is None else 1000 + stamp
        self.install(player, timeline(fade=0))
        self.render(player, now)
        self.assertEqual(player.get_audible(), (None, set()))
        now = 1010.1
        self.render(player, now)
        self.install(player, timeline("two", at=1012.0, fade=0))
        self.assertEqual(player.get_audible(), ("one", {1}))
        now = 1012.1
        self.render(player, now)
        self.assertEqual(player.get_audible(), ("two", {1}))
        player.set_muted(True)
        self.assertEqual(player.get_audible(), ("two", set()))
        player.set_muted(False)
        player.set_spatial_room({"version": 1, "off": ["here:0"]}, "here")
        self.assertEqual(player.get_audible(), ("two", set()))
        player.set_spatial_room({
            "version": 1, "enabled": True, "tracks": [],
            "speakers": [{"id": "elsewhere:0", "x": 0, "y": 0}],
        }, "here")
        self.render(player, now, frames=4800)
        self.assertEqual(player.get_audible(), ("two", set()))
        player._last_callback_at -= RESUME_GAP_SECONDS + 0.1
        self.assertEqual(player.get_audible(), (None, set()))

    def test_calibration_chirp_uses_the_same_output_delay_as_the_mix(self):
        first, corrected = self.player(), self.player()
        corrected.set_output_delay(23)
        first.schedule_calibration([0], [1010])
        corrected.schedule_calibration([0], [1010])
        baseline = self.render(first, 1010.01, 256)
        self.assertGreater(float(np.max(np.abs(baseline))), 0.001)
        self.assertFalse(np.any(self.render(corrected, 1010.01, 256)))
        np.testing.assert_allclose(self.render(corrected, 1010.033, 256), baseline, atol=1e-7)

    def test_walk_calibration_applies_a_156_ms_correction_without_clamping(self):
        first, corrected = self.player(), self.player()
        corrected.set_output_delay(156)
        corrected.set_output_delay(251)
        first.schedule_calibration([0], [1010])
        corrected.schedule_calibration([0], [1010])
        expected = self.render(first, 1010.02, 256)
        self.assertGreater(float(np.max(np.abs(expected))), 0.1)
        self.assertFalse(np.any(self.render(corrected, 1010.020, 256)))
        np.testing.assert_allclose(self.render(corrected, 1010.176, 256), expected, atol=1e-7)

    def test_calibration_chirp_is_audible_and_below_full_scale(self):
        player = self.player()
        player.schedule_calibration([0], [1010])
        audio = self.render(player, 1010.0, 3120)
        peak = float(np.max(np.abs(audio)))
        self.assertGreater(peak, 0.48)
        self.assertLessEqual(peak, 0.50)
        self.assertFalse(np.any(self.render(player, 1010.07)))

    def test_calibration_auto_mutes_mix_even_on_the_receiver_without_chirps(self):
        silent, target = self.player(), self.player()
        for player in (silent, target):
            self.install(player, timeline(fade=0))
            self.assertGreater(float(np.max(self.render(player, 1010))), 0.4)
            player.quiet_for_calibration(1010.1, 1010.9)
        target.schedule_calibration([0], [1010.4])
        self.assertFalse(np.any(self.render(silent, 1010.4, 3120)))
        self.assertGreater(float(np.max(np.abs(self.render(target, 1010.4, 3120)))), 0.48)
        self.assertGreater(float(np.max(self.render(silent, 1010.95))), 0.4)

    def test_different_start_times_output_latencies_and_device_clock_origins_align(self):
        signal = np.sin(np.arange(48000) * 2 * np.pi * 71 / 48000).astype(np.float32)[:, None] * 0.1
        first, late = self.player(), self.player(anchor=(800, 100))
        self.install(first, timeline(fade=0), data=signal)
        self.render(first, 1030, 480)
        self.install(late, timeline(fade=0), data=signal)
        a = self.render(first, 1030.01, latency=0.01)
        b = self.render(late, 1030.01, latency=0.19)
        np.testing.assert_allclose(a, b, atol=1e-7)

    def test_live_reverb_edits_ramp_the_send_and_keep_loop_phase_in_both_mixers(self):
        for synchronized in (True, False):
            with self.subTest(synchronized=synchronized):
                player = self.player()
                player.renderer = make_renderer(player.layout, player.fs)
                player.reverb.process = Mock(side_effect=lambda send, **_: np.zeros((len(send), 1), np.float32))
                if synchronized:
                    self.install(player, timeline(fade=0))
                else:
                    player.queue_sound("one.wav", 1, sound_id="1")
                    data = np.full((48000, 1), 0.5, np.float32)
                    with patch("app.player.sf.read", return_value=(data, 48000)):
                        player.dequeue_cosound()
                    player.active_tracks["one.wav"]["curr_gain"] = 1.0
                frames = player._reverb_fade_samples // 2
                settings = {"default": 0.75, "sounds": {"1": 0.0}}
                def render(block):
                    dry = self.render(player, 1030 + block * frames / player.fs, frames)
                    np.testing.assert_allclose(dry, 0.5)
                    return player.reverb.process.call_args.args[0]

                np.testing.assert_allclose(render(0), 0.5)
                player.set_track_reverb(settings)
                first, second = render(1), render(2)
                self.assertGreater(first[0], 0.49)
                self.assertAlmostEqual(first[-1], 0.25, places=5)
                self.assertAlmostEqual(second[-1], 0.0)
                player.set_track_reverb({"default": 0.75, "sounds": {}})
                render(3)
                self.assertAlmostEqual(render(4)[-1], 0.375)
                player.set_track_reverb(settings, enabled=False)
                render(5)
                self.assertAlmostEqual(render(6)[-1], 0.0)
                self.assertFalse(player.reverb.process.call_args.kwargs["enabled"])
                player.set_track_reverb(None)
                render(7)
                self.assertAlmostEqual(render(8)[-1], 0.5)
                self.assertTrue(player.reverb.process.call_args.kwargs["enabled"])
                pointer = "sync_ptr" if synchronized else "ptr"
                self.assertAlmostEqual(player.active_tracks["one.wav"][pointer], frames * 9, places=4)

    def test_legacy_tracks_with_sound_ids_can_join_a_new_server_timeline(self):
        player = self.player()
        with patch("app.player.sf.read", return_value=(np.ones((48000, 1), np.float32), 48000)):
            player.queue_sound("one.wav", 1, sound_id=1)
            player.queue_sound("old.wav", 1, sound_id=2)
            player.dequeue_cosound()
        self.install(player, timeline(fade=0))
        np.testing.assert_allclose(self.render(player, 1030), 0.5)
        self.assertEqual(set(player.active_tracks), {"one.wav"})

    def test_shared_fade_starts_at_sample_inside_callback(self):
        player = self.player()
        self.install(player, timeline(fade=0), settle=False)
        out = self.render(player, 1010 - 10 / player.fs, 32)
        np.testing.assert_array_equal(out[:10], 0)
        np.testing.assert_allclose(out[10:], 0.5)

    def test_on_time_crossfade_follows_only_the_shared_envelopes(self):
        for fade in (0, 2, 8, 30):
            with self.subTest(fade=fade):
                player = self.player()
                data = np.ones((48000, 1), np.float32)
                self.install(player, timeline(fade=0), gain=0.8, data=data, settle=False)
                self.render(player, 1010)
                previous = [{"sound_id": 1, "gain": 0.8}]
                with patch("app.player.sf.read", return_value=(data, 48000)):
                    player.schedule_cosound(
                        {"1": "one.wav", "2": "two.wav"}, [{"sound_id": 2, "gain": 0.6}],
                        timeline("two", 1030, previous, fade),
                    )

                # A single sample makes each track's peak its instantaneous gain.
                for elapsed in range(fade + 1):
                    self.render(player, 1030 + elapsed, frames=1)
                    levels = player.get_levels()
                    progress = elapsed / fade if fade else 1.0
                    self.assertAlmostEqual(levels["one.wav"], 0.8 * (1 - progress))
                    self.assertAlmostEqual(levels["two.wav"], 0.6 * progress)

    def test_midfade_update_keeps_old_envelope_until_boundary(self):
        player = self.player()
        self.install(player, settle=False)
        update = timeline("two", 1014, [{"sound_id": 1, "gain": 0.5}])
        self.install(player, update, gain=0, settle=False)
        # Both revisions are already queued when the first track starts.
        self.render(player, 1010)
        self.assertAlmostEqual(float(self.render(player, 1013)[0]), 0.5 * 3 / 8, places=6)
        self.assertAlmostEqual(float(self.render(player, 1014)[0]), 0.25, places=6)
        self.assertAlmostEqual(float(self.render(player, 1018)[0]), 0.125, places=6)
        np.testing.assert_array_equal(self.render(player, 1023), 0)
        self.assertEqual(player.active_tracks, {})

    def test_late_join_enters_current_fade_and_pending_join_waits_deadline(self):
        late = self.player()
        update = timeline("two", 1014, [{"sound_id": 1, "gain": 0.5}])
        self.install(late, update, gain=0, settle=False)
        np.testing.assert_array_equal(self.render(late, 1013), 0)
        self.assertAlmostEqual(float(self.render(late, 1018)[0]), 0.125, places=6)

    def test_an_arrival_the_shared_fade_already_passed_still_enters_from_zero(self):
        """A download outlasting the server fade must not land at full gain."""
        player = self.player()
        self.install(player, timeline(fade=8.0), settle=False)
        self.assertAlmostEqual(float(self.render(player, 1030)[0]), 0.0, places=6)
        # The loop is exactly one second, so whole-second steps leave its phase
        # untouched and no buffer here sits inside a seek crossfade.
        third = self.render(player, 1030 + LOCAL_ENTRY_FADE_SECONDS / 3)
        np.testing.assert_allclose(third, 0.5 / 3, atol=1e-3)
        settled = self.render(player, 1030 + LOCAL_ENTRY_FADE_SECONDS + 1)
        np.testing.assert_allclose(settled, 0.5, atol=1e-6)

    def test_joining_a_room_already_at_these_gains_swells_instead_of_snapping(self):
        """A cold start needs a ramp even at a boundary with nonzero previous gain."""
        for start in (1010, 1200):
            with self.subTest(start=start):
                player = self.player()
                settled_mix = timeline(previous=[{"sound_id": 1, "gain": 1}], fade=8.0)
                self.install(player, settled_mix, settle=False)
                self.assertAlmostEqual(float(self.render(player, start)[0]), 0.0, places=6)
                half = self.render(player, start + LOCAL_ENTRY_FADE_SECONDS / 2)
                self.assertAlmostEqual(float(half[0]), 0.25, places=2)

    def test_an_output_stream_returning_from_a_gap_swells_back(self):
        player = self.player()
        self.install(player, timeline(fade=0), settle=False)
        self.render(player, 1010)
        np.testing.assert_allclose(self.render(player, 1030), 0.5)
        # The gap ends exactly as a second track would normally cut in.
        layers = [{"sound_id": 1, "gain": 1}, {"sound_id": 2, "gain": 1}]
        data = np.full((48000, 1), 0.5, np.float32)
        with patch("app.player.sf.read", return_value=(data, 48000)):
            player.schedule_cosound(
                {"1": "one.wav", "2": "two.wav"}, layers, timeline("two", 1040, layers[:1], fade=0)
            )
        # Buffers stopped arriving: a sleep, a driver stall, a device change.
        player._last_callback_at = monotonic() - RESUME_GAP_SECONDS - 0.5
        for elapsed in (0, 5, 15):
            self.render(player, 1040 + elapsed, frames=1)
            levels = player.get_levels()
            for path in ("one.wav", "two.wav"):
                self.assertAlmostEqual(levels[path], 0.5 * elapsed / LOCAL_ENTRY_FADE_SECONDS)

    def test_a_buffer_arriving_on_schedule_is_not_mistaken_for_a_gap(self):
        player = self.player()
        self.install(player, timeline(fade=0))
        for moment in (1030, 1031, 1032):
            np.testing.assert_allclose(self.render(player, moment), 0.5)

    def test_entering_under_the_local_fade_does_not_cost_shared_loop_phase(self):
        signal = np.sin(np.arange(48000) * 2 * np.pi * 71 / 48000).astype(np.float32)[:, None] * 0.1
        settled, arriving = self.player(), self.player()
        self.install(settled, timeline(fade=0), data=signal)
        self.install(arriving, timeline(fade=0), data=signal, settle=False)
        quiet = self.render(arriving, 1030, 480)
        loud = self.render(settled, 1030, 480)
        # The newcomer is still swelling, so it must be quieter — but it reads
        # the loop from the same shared position, not from its own start.
        self.assertLess(float(np.max(np.abs(quiet))), float(np.max(np.abs(loud))))
        self.assertAlmostEqual(
            settled.active_tracks["one.wav"]["sync_ptr"],
            arriving.active_tracks["one.wav"]["sync_ptr"],
            places=6,
        )

    def test_initial_clock_lock_waits_without_advancing_local_audio(self):
        player = self.player()
        self.install(player, timeline(fade=0))
        player.clock.server_time = lambda value=None: None
        np.testing.assert_array_equal(self.render(player, 1012), 0)
        self.assertNotIn("sync_ptr", player.active_tracks["one.wav"])
        player.clock.server_time = lambda value=None: 1000 + (value or 0)
        np.testing.assert_allclose(self.render(player, 1013), 0.5)

    def test_unsupported_output_timing_is_reported_and_does_not_free_run(self):
        player = self.player()
        self.install(player)
        out = np.ones((16, 1), np.float32)
        player._audio_callback(out, 16, SimpleNamespace(currentTime=0, outputBufferDacTime=0), None)
        np.testing.assert_array_equal(out, 0)
        self.assertFalse(player._dac_timing_available)

    def test_no_clock_or_output_timing_does_not_accumulate_revisions(self):
        for clock_ready in (False, True):
            player = self.player()
            player.clock.ready = clock_ready
            player._dac_timing_available = False
            for revision in range(50):
                self.install(player, timeline(str(revision), 1010 + revision))
            self.assertEqual(len(player._sync_plans), 1)
            self.assertEqual(len(player.active_tracks), 1)

    def test_python_callback_delay_does_not_move_hardware_deadline(self):
        player = self.player(anchor=(500, 40))
        with patch("app.player.monotonic", return_value=99999):
            got = player._server_output_time(SimpleNamespace(currentTime=500.02, outputBufferDacTime=500.1))
        self.assertAlmostEqual(got, 1040.1)

    def test_output_clock_bridge_rejects_scheduler_delayed_measurement(self):
        player = self.player(anchor=(500, 40))
        player.stream.time = 700
        with patch("app.player.monotonic", side_effect=[100, 100.02]):
            player._capture_audio_clock()
        self.assertEqual(player._audio_clock_anchor, (500, 40))
        with patch("app.player.monotonic", side_effect=[100, 100.00002]):
            player._capture_audio_clock()
        self.assertEqual(player._audio_clock_anchor, (700, 100.00001))

    def test_vote_chimes_use_same_note_and_sample_deadline(self):
        first, second = self.player(), self.player(anchor=(600, 100))
        first._vote_chime_degree = 5
        second._vote_chime_degree = 1
        for player in (first, second):
            player.play_vote_chime(1, play_at=1012, vote_id=83)
        a = self.render(first, 1012 - 10 / first.fs, 256, latency=0.1)
        b = self.render(second, 1012 - 10 / second.fs, 256, latency=0.2)
        np.testing.assert_array_equal(a[:10], 0)
        np.testing.assert_allclose(a, b, atol=1e-7)
        self.assertGreater(float(np.max(np.abs(a))), 0)

    def test_failed_new_asset_leaves_playing_timeline_untouched(self):
        player = self.player()
        self.install(player)
        with patch("app.player.sf.read", side_effect=ValueError("bad audio")):
            with self.assertRaises(ValueError):
                player.schedule_cosound({"2": "bad.wav"}, [{"sound_id": 2, "gain": 1}], timeline("two", 1020))
        self.assertEqual(player._sync_plans[-1].revision, "one")
        self.assertEqual(set(player.active_tracks), {"one.wav"})

    def test_a_sound_missing_at_install_joins_the_same_revision_later(self):
        player = self.player()
        self.install(player, settle=False)
        self.render(player, 1010)
        descriptor = timeline("two", 1020, previous=[{"sound_id": 1, "gain": 1}])
        layers = [{"sound_id": 1, "gain": 1}, {"sound_id": 2, "gain": 1}]
        loaded = (np.ones((48000, 1), np.float32) * 0.5, 48000)

        with patch("app.player.sf.read", return_value=loaded):
            skipped = player.schedule_cosound({"1": "one.wav"}, layers, descriptor)

        # Sound 2 could not be prepared, so the layer beside it transitions
        # alone rather than the whole revision being refused.
        self.assertEqual(skipped, ["2"])
        self.assertEqual(set(player.active_tracks), {"one.wav"})
        self.assertEqual(len(player._sync_plans), 2)

        with patch("app.player.sf.read", return_value=loaded):
            readmitted = player.schedule_cosound(
                {"1": "one.wav", "2": "two.wav"}, layers, descriptor
            )

        self.assertEqual(readmitted, [])
        self.assertEqual(set(player.active_tracks), {"one.wav", "two.wav"})
        # Admitted into the installed revision, not queued as another one.
        self.assertEqual(len(player._sync_plans), 2)
        self.assertEqual(player._sync_plans[-1].revision, "two")
        self.assertEqual(
            player.active_tracks["two.wav"]["entry_fade"], LOCAL_ENTRY_FADE_SECONDS
        )
        # The download missed the first two seconds of the eight-second fade.
        self.render(player, 1022, frames=1)
        self.assertEqual(player.get_levels()["two.wav"], 0.0)
        self.render(player, 1024, frames=1)
        expected = 0.5 * (4 / 8) * (2 / LOCAL_ENTRY_FADE_SECONDS)
        self.assertAlmostEqual(player.get_levels()["two.wav"], expected)

    def test_a_revision_with_nothing_loadable_leaves_the_mix_playing(self):
        player = self.player()
        self.install(player)
        layers = [{"sound_id": 2, "gain": 1}]

        with self.assertRaises(ValueError):
            player.schedule_cosound({}, layers, timeline("two", 1020))

        self.assertEqual(player._sync_plans[-1].revision, "one")
        self.assertEqual(set(player.active_tracks), {"one.wav"})

    def test_room_move_changes_speaker_amplitudes_without_moving_loop_phase(self):
        left, right = self.player(), self.player()
        room = {"version": 1, "enabled": True, "tracks": [{"sound_id": 1, "x": 0, "y": 0.5}],
                "speakers": [{"id": "left:0", "x": 0, "y": 0.5}, {"id": "right:0", "x": 1, "y": 0.5}]}
        for player, name in [(left, "left"), (right, "right")]:
            self.install(player, timeline(fade=0))
            player.set_spatial_room(room, name)
        for instance, expected in [(left, 0.5), (right, 0.0)]:
            self.assertAlmostEqual(self.render(instance, 1030, 4800)[-1], expected)
        room["tracks"][0]["x"] = 1
        for instance, name, expected in [(left, "left", 0.0), (right, "right", 0.5)]:
            instance.set_spatial_room(room, name)
            self.assertAlmostEqual(self.render(instance, 1030.1, 4800)[-1], expected)
            self.assertEqual(len(instance._sync_plans), 1)
        self.assertEqual(left.active_tracks["one.wav"]["sync_ptr"], right.active_tracks["one.wav"]["sync_ptr"])

    def test_old_snapshots_and_repeated_polls_do_not_restart_or_reload(self):
        player = self.player()
        self.install(player, timeline("latest", 1020))
        with patch("app.player.sf.read") as read:
            player.schedule_cosound({"1": "one.wav"}, [{"sound_id": 1, "gain": 1}], timeline("latest", 1020))
            player.schedule_cosound({"1": "one.wav"}, [{"sound_id": 1, "gain": 1}], timeline("old", 1015))
        read.assert_not_called()
        self.assertEqual(len(player._sync_plans), 1)

    def test_legacy_server_downgrade_resumes_local_mixer_safely(self):
        player = self.player()
        self.install(player)
        self.render(player, 1030)
        player.queue_sound("one.wav", 0.7)
        with patch("app.player.sf.read", return_value=(np.ones((480, 1), np.float32), 48000)):
            player.dequeue_cosound()
        self.assertEqual(player._sync_plans, [])
        self.assertTrue(np.isfinite(self.render(player, 1030.01)).all())

    def test_duration_before_resample_is_preserved(self):
        player = self.player(fs=44100)
        self.install(player, data=np.ones((48001, 1), np.float32))
        self.assertEqual(player.active_tracks["one.wav"]["duration"], 48001 / 48000)
        self.assertNotEqual(len(player.active_tracks["one.wav"]["data"]) / 44100, 48001 / 48000)

    def test_deterministic_source_positions_survive_different_process_histories(self):
        first, second = self.player(), self.player()
        first._pos_idx = 25
        second._pos_idx = 2
        self.install(first)
        self.install(second)
        self.assertEqual(first.active_tracks["one.wav"]["azimuth"], second.active_tracks["one.wav"]["azimuth"])


class LoopPhaseTests(unittest.TestCase):
    def test_device_rate_rounding_does_not_accumulate_after_a_day(self):
        duration = 48001 / 48000
        expected_phase = ((86400.25 - 10) % duration) / duration
        for fs in (44100, 48000, 96000):
            length = round(duration * fs)
            data = (np.arange(length) / length).astype(np.float32)[:, None]
            track = {"data": data, "duration": duration}
            chunk = loop_chunk(track, 16, 86400.25, 10, fs)
            self.assertAlmostEqual(float(chunk[0, 0]), expected_phase, places=6)

    def test_independent_dac_drift_is_continuously_corrected(self):
        fs, frames = 48000, 480
        for drift in (-0.0001, 0.0001):
            track = {"data": np.ones((48001, 1), np.float32), "duration": 48001 / fs}
            for block in range(6000):
                when = 100 + block * frames / (fs * (1 + drift))
                loop_chunk(track, frames, when, 10, fs)
            self.assertLess(abs(track["sync_error_ms"]), 0.1)

    def test_large_dropout_rejoins_with_declick_and_no_permanent_lag(self):
        track = {"data": np.arange(48000, dtype=np.float32)[:, None] / 48000, "duration": 1}
        loop_chunk(track, 480, 10, 10, 48000)
        chunk = loop_chunk(track, 480, 10.5, 10, 48000)
        # The old position leads the crossfade, and the new one takes over
        # once the 50 ms fade (five 480-frame blocks) has run.
        self.assertAlmostEqual(float(chunk[0, 0]), 0.01, places=6)
        for block in range(1, 5):
            chunk = loop_chunk(track, 480, 10.5 + block * 0.01, 10, 48000)
        self.assertNotIn("fade_ptr", track)
        chunk = loop_chunk(track, 480, 10.55, 10, 48000)
        self.assertAlmostEqual(float(chunk[0, 0]), 0.55, places=5)
        self.assertLess(abs(track["sync_error_ms"]), 1e-6)

    def test_skipped_device_cycle_catches_up_by_gliding_not_jumping(self):
        fs, frames = 48000, 1024
        track = {"data": np.ones((48000, 1), np.float32), "duration": 1}
        block = frames / fs
        loop_chunk(track, frames, 100, 10, fs)
        corrections = []
        for index in range(2, 800):  # index 1 is the cycle CoreAudio dropped
            loop_chunk(track, frames, 100 + index * block, 10, fs)
            self.assertNotIn("fade_ptr", track)
            corrections.append(track["sync_correction"])
        steps = np.abs(np.diff([0.0] + corrections))
        self.assertLessEqual(max(corrections), MAX_CORRECTION)
        self.assertLessEqual(steps.max(), MAX_CORRECTION * block / CORRECTION_SLEW_SECONDS + 1e-12)
        # Settles without overshooting into a lead it then has to give back.
        self.assertGreaterEqual(min(corrections), 0)
        self.assertLess(abs(track["sync_error_ms"]), 0.01)

    def test_error_below_seek_threshold_is_recovered_in_seconds(self):
        fs, frames = 48000, 480
        track = {"data": np.ones((48000, 1), np.float32), "duration": 1}
        loop_chunk(track, frames, 100, 10, fs)
        track["sync_ptr"] = (track["sync_ptr"] - 0.2 * fs) % 48000  # 200 ms behind
        for index in range(1, 100 * 60):
            loop_chunk(track, frames, 100 + index * frames / fs, 10, fs)
            self.assertNotIn("fade_ptr", track)
        self.assertLess(abs(track["sync_error_ms"]), 0.1)

    def test_invalid_schedule_rejected(self):
        for descriptor in ({}, timeline(fade=-1), timeline(at=float("nan"))):
            with self.assertRaises(ValueError):
                PlaybackPlan.parse(descriptor, [])


if __name__ == "__main__":
    unittest.main()
