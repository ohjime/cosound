import json
import threading
import unittest
from unittest.mock import Mock

import numpy as np

from app.chime import VOTE_CHIME_RMS_FLOOR, chime_loudness
from app.layout import SpeakerLayout
from app.live import _receive_changes
from app.output_test import (
    OUTPUT_TEST_BURSTS,
    OUTPUT_TEST_PEAK_CEILING,
    OUTPUT_TEST_RMS_RATIO,
    output_test_burst,
)
from app.player import SoundDevicePlayer
from app.room import RoomPanner
from app import tui


FS = 48000
CHANNELS = 6


def make_player():
    player = SoundDevicePlayer.__new__(SoundDevicePlayer)
    player.lock = threading.Lock()
    player.channels = CHANNELS
    player.master_gain = 1.0
    player.muted = False
    player._program_effects_enabled = True
    player.active_tracks = {}
    player.fs = FS
    player._room_panner = RoomPanner(FS, SpeakerLayout(CHANNELS, "upmix", "low"))
    player._vote_chime = ()
    player._vote_chime_positions = []
    player._vote_chime_peak = player._vote_chime_loudness = 0.0
    player._vote_chime_volume = 0.5
    player._mix_rms = 0.0
    player.renderer = Mock()
    player.renderer.render.side_effect = lambda sources, frames: (
        np.zeros((frames, CHANNELS), np.float32), np.zeros(frames, np.float32)
    )
    player.reverb = Mock()
    player.reverb.process.side_effect = lambda send, **_: np.zeros((len(send), CHANNELS), np.float32)
    return player


def render(player, frames):
    output = np.empty((frames, CHANNELS), np.float32)
    player._audio_callback(output, frames, None, None)
    return output


class OutputTestSignalTests(unittest.TestCase):
    def test_burst_is_four_pulses_of_bounded_noise(self):
        burst = output_test_burst(FS)
        self.assertAlmostEqual(float(np.max(np.abs(burst))), 1.0, places=5)
        self.assertEqual(len(burst), round(FS * 0.5) * OUTPUT_TEST_BURSTS)
        # Silence between pulses, so the rhythm stands out from ambience.
        period = round(FS * 0.5)
        for pulse in range(OUTPUT_TEST_BURSTS):
            gap = burst[pulse * period + round(FS * 0.32): (pulse + 1) * period]
            np.testing.assert_array_equal(gap, 0)
        np.testing.assert_array_equal(output_test_burst(FS), burst)


class OutputTestPlaybackTests(unittest.TestCase):
    def test_only_the_named_channel_sounds_and_the_burst_ends(self):
        player = make_player()
        player.test_output([4])
        length = len(player._output_test_burst[0])
        output = render(player, length + 64)
        silent = [channel for channel in range(CHANNELS) if channel != 4]
        np.testing.assert_array_equal(output[:, silent], 0)
        self.assertGreater(np.max(np.abs(output[:, 4])), 0.05)
        np.testing.assert_array_equal(output[length:, 4], 0)
        self.assertIsNone(player._output_test)
        np.testing.assert_array_equal(render(player, 1024), 0)

    def test_level_follows_the_mix_floor_and_never_exceeds_the_ceiling(self):
        player = make_player()
        player.test_output([0])
        length = len(player._output_test_burst[0])
        output = render(player, length)[:, 0]
        self.assertLessEqual(np.max(np.abs(output)), OUTPUT_TEST_PEAK_CEILING + 1e-6)
        expected = OUTPUT_TEST_RMS_RATIO * VOTE_CHIME_RMS_FLOOR
        loudness = chime_loudness(output, FS)
        self.assertLessEqual(loudness, expected * 1.01)
        self.assertGreater(loudness, expected * 0.5)

    def test_master_volume_and_mute_apply(self):
        loud = make_player()
        loud.test_output([1])
        reference = np.max(np.abs(render(loud, 4800)))
        quiet = make_player()
        quiet.master_gain = 0.02
        quiet.test_output([1])
        np.testing.assert_allclose(np.max(np.abs(render(quiet, 4800))), reference * 0.02, rtol=1e-5)
        muted = make_player()
        muted.muted = True
        muted.test_output([1])
        np.testing.assert_array_equal(render(muted, 4800), 0)

    def test_a_new_press_restarts_on_the_new_channel_only(self):
        player = make_player()
        player.test_output([2])
        render(player, 4800)
        player.test_output([3])
        output = render(player, 4800)
        np.testing.assert_array_equal(output[:, 2], 0)
        self.assertGreater(np.max(np.abs(output[:, 3])), 0)
        self.assertEqual(player._output_test, ([3], 4800))

    def test_a_grouped_speaker_sounds_all_its_channels_at_one_channels_level(self):
        single = make_player()
        single.test_output([1])
        alone = render(single, 9600)[:, 1]
        group = make_player()
        group.test_output([1, 3])
        output = render(group, 9600)
        np.testing.assert_array_equal(output[:, 1], output[:, 3])
        np.testing.assert_allclose(output[:, 1], alone / np.sqrt(2), rtol=1e-5, atol=1e-7)
        np.testing.assert_array_equal(output[:, [0, 2, 4, 5]], 0)

    def test_rejects_channels_this_device_does_not_have(self):
        player = make_player()
        for channels in ([-1], [CHANNELS], [True], [1.0], ["1"], [], [2, 2]):
            with self.subTest(channels=channels), self.assertRaises(ValueError):
                player.test_output(channels)
        self.assertIsNone(getattr(player, "_output_test", None))


class OutputTestEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_requests_are_forwarded_without_refreshing(self):
        events = [
            {"instance_id": "abc", "channels": [2, 3]},
            {"instance_id": "abc", "channels": [-1]},
            {"instance_id": "abc", "channels": [True]},
            {"instance_id": "abc", "channels": []},
            {"instance_id": "abc", "channels": 2},
            {"instance_id": 7, "channels": [2]},
            {"channels": [2]},
        ]

        class Socket:
            async def recv(self):
                return json.dumps({"type": "player.ready", "schema_version": 1})

            async def __aiter__(self):
                for event in events:
                    yield json.dumps({"type": "player.test_output", "schema_version": 1, **event})

        refresh, tested = Mock(), Mock()
        await _receive_changes(Socket(), refresh, Mock(), on_test_output=tested)
        tested.assert_called_once_with("abc", [2, 3])
        refresh.assert_called_once_with()  # Ready only.

    def test_only_this_instances_own_outputs_play(self):
        player = Mock()
        presence = {"instance_id": "mine", "name": "Studio", "channels": [0, 1, 2]}
        app = tui.CosoundPlayerApp("key", {}, player, presence=presence)
        app.notify = Mock()
        app._test_output("theirs", [1])
        app._test_output("mine", [2, 5])
        player.test_output.assert_not_called()
        app._test_output("mine", [1, 2])
        player.test_output.assert_called_once_with([1, 2])
        app.notify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
