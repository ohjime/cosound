import threading
import unittest
from unittest.mock import Mock

import numpy as np

from app.layout import SpeakerLayout, even_ring
from app.player import SoundDevicePlayer
from app.reverb import FDNReverb
from app.room import RoomPanner, off_channels
from app.spatial import DecorrelatedUpmixRenderer, VBAPRenderer

FS = 48000


def source(frames, value=0.5, azimuth=None):
    return {"signal": np.full((frames, 1), value, np.float32), "azimuth": azimuth}


class OffChannelSnapshotTests(unittest.TestCase):
    def test_only_this_devices_switched_off_channels_are_read(self):
        room = {"version": 1, "enabled": False, "speakers": [], "tracks": [],
                "off": ["mine:3", "mine:0", "theirs:1", "mine:x", "mine:3"]}
        self.assertEqual(off_channels(room, "mine"), [0, 3])
        self.assertEqual(off_channels(room, "theirs"), [1])
        # Older servers send no list, and an unknown version is ignored.
        self.assertEqual(off_channels({"version": 1}, "mine"), [])
        self.assertEqual(off_channels({"version": 2, "off": ["mine:1"]}, "mine"), [])
        self.assertEqual(off_channels(None, "mine"), [])
        for bad in ({"version": 1, "off": "mine:1"}, {"version": 1, "off": [1]}, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                off_channels(bad, "mine")


class RendererTests(unittest.TestCase):
    def test_upmix_shares_the_field_among_channels_left_on(self):
        renderer = DecorrelatedUpmixRenderer(SpeakerLayout(22, "upmix", "low", list(range(22))), FS)
        renderer.set_active([2, 3, 4, 5, 6, 7, 8, 9])
        frames = 48000
        noise = {"signal": np.random.default_rng(1).standard_normal((frames, 1)).astype(np.float32) * 0.1}
        out, _ = renderer.render([noise], frames)
        silent = [c for c in range(22) if not 2 <= c <= 9]
        np.testing.assert_array_equal(out[:, silent], 0)
        self.assertEqual(renderer._plan[1], np.sqrt(2 / 8))
        # Same total power as eight channels of their own would carry.
        full = DecorrelatedUpmixRenderer(SpeakerLayout(8, "upmix", "low", list(range(8))), FS)
        reference, _ = full.render([noise], frames)
        np.testing.assert_allclose(np.sum(out[2048:] ** 2), np.sum(reference[2048:] ** 2), rtol=0.02)

    def test_vbap_pans_between_remaining_speakers_instead_of_into_a_gap(self):
        layout = SpeakerLayout(8, "vbap", "medium", list(range(8)), even_ring(8))
        renderer = VBAPRenderer(layout, FS)
        frames = 256
        out, _ = renderer.render([source(frames, azimuth=90.0)], frames)
        self.assertGreater(np.max(np.abs(out[:, 2])), 0)  # Channel 2 sits at +90°.
        renderer.set_active([0, 1, 3, 4, 5, 6, 7])
        out, _ = renderer.render([source(frames, azimuth=90.0)], frames)
        np.testing.assert_array_equal(out[:, 2], 0)
        self.assertGreater(np.max(np.abs(out[:, 1])), 0)
        self.assertGreater(np.max(np.abs(out[:, 3])), 0)
        self.assertAlmostEqual(float(np.sum(out[0] ** 2)), 0.25, places=5)
        renderer.set_active([])
        out, send = renderer.render([source(frames, azimuth=90.0)], frames)
        np.testing.assert_array_equal(out, 0)
        self.assertGreater(np.max(np.abs(send)), 0)


class PlayerMaskTests(unittest.TestCase):
    channels = 6

    def player(self):
        player = SoundDevicePlayer.__new__(SoundDevicePlayer)
        player.lock = threading.Lock()
        player.channels = self.channels
        player.master_gain = 1.0
        player.muted = False
        player._program_effects_enabled = True
        player.active_tracks = {}
        player.fs = FS
        player._room_panner = RoomPanner(FS, SpeakerLayout(self.channels, "upmix", "low"))
        player._room_plan = None
        player._vote_chime = ()
        player._vote_chime_positions = []
        player._vote_chime_peak = player._vote_chime_loudness = 0.0
        player._vote_chime_volume = 0.5
        player._mix_rms = 0.0
        player.renderer = Mock()
        player.renderer.render.side_effect = lambda sources, frames: (
            np.full((frames, self.channels), 0.1, np.float32), np.ones(frames, np.float32)
        )
        player.reverb = FDNReverb(self.channels, FS)
        return player

    def render(self, player, frames=8192):
        output = np.empty((frames, self.channels), np.float32)
        player._audio_callback(output, frames, None, None)
        return output

    def test_switched_off_channels_are_silent_and_test_still_reaches_them(self):
        player = self.player()
        room = {"version": 1, "enabled": False, "speakers": [], "tracks": [], "off": ["me:1", "me:4", "me:9"]}
        player.set_spatial_room(room, "me")
        player.renderer.set_active.assert_called_once_with([0, 2, 3, 5])
        output = self.render(player)
        np.testing.assert_array_equal(output[:, [1, 4]], 0)
        self.assertTrue(np.all(np.abs(output[:, [0, 2, 3, 5]]) > 0))
        player.test_output([4])
        output = self.render(player)
        self.assertGreater(np.max(np.abs(output[:, 4])), 0)
        np.testing.assert_array_equal(output[:, 1], 0)

    def test_turning_channels_back_on_restores_them_and_unchanged_lists_do_not_rebuild(self):
        player = self.player()
        room = {"version": 1, "enabled": False, "speakers": [], "tracks": [], "off": ["me:1"]}
        player.set_spatial_room(room, "me")
        player.set_spatial_room(room, "me")
        self.assertEqual(player.renderer.set_active.call_count, 1)
        player.set_spatial_room({**room, "off": []}, "me")
        player.renderer.set_active.assert_called_with(list(range(self.channels)))
        self.assertTrue(np.all(np.abs(self.render(player)) > 0))

    def test_level_reference_ignores_silent_channels(self):
        def even(player):
            player.reverb = Mock()
            player.reverb.process.side_effect = lambda send, **_: np.full((len(send), self.channels), 0.05, np.float32)
            return player

        on = even(self.player())
        self.render(on)
        masked = even(self.player())
        masked.set_spatial_room({"version": 1, "off": ["me:0", "me:1", "me:2"]}, "me")
        self.render(masked)
        self.assertAlmostEqual(masked._mix_rms, on._mix_rms, places=6)


if __name__ == "__main__":
    unittest.main()
