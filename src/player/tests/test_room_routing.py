import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import numpy as np

from app.client import announce_speakers
from app.devices import OutputDevice
from app.layout import SpeakerLayout, infer_layout
from app.presence import speaker_presence
from app.room import RoomGains, RoomPanner


def snapshot(tracks):
    return {
        "version": 1, "enabled": True,
        "speakers": [
            {"id": "front:0", "x": 0.0, "y": 0.5},
            {"id": "front:1", "x": 1.0, "y": 0.5},
            {"id": "back:0", "x": 0.5, "y": 1.0},
        ],
        "tracks": tracks,
    }


class RoomTests(unittest.TestCase):
    def test_energy_is_normalized_across_devices_and_unplaced_layers_use_centre(self):
        room = snapshot([{"sound_id": 5, "x": 0.8, "y": 0.5}])
        front = RoomGains.from_snapshot(room, "front", 2)
        back = RoomGains.from_snapshot(room, "back", 1)
        np.testing.assert_allclose(front.centre, np.ones(2) / np.sqrt(3))
        np.testing.assert_allclose(back.centre, [1 / np.sqrt(3)])
        gains = np.concatenate([front.tracks["5"], back.tracks["5"]])
        self.assertAlmostEqual(np.linalg.norm(gains), 1.0, places=6)
        self.assertGreater(gains[1], gains[2])
        self.assertGreater(gains[2], gains[0])

    def test_coincident_speakers_split_exact_hit_and_other_channels_are_quiet(self):
        room = snapshot([{"sound_id": 5, "x": 1, "y": 0.5}])
        room["speakers"].append({"id": "back:2", "x": 1, "y": 0.5})
        back = RoomGains.from_snapshot(room, "back", 3)
        np.testing.assert_allclose(back.tracks["5"], [0, 0, 1 / np.sqrt(2)])
        front = RoomGains.from_snapshot(room, "front", 2)
        np.testing.assert_allclose(front.tracks["5"], [0, 1 / np.sqrt(2)])

    def test_grouped_channels_count_as_one_speaker_and_split_its_share(self):
        speakers = [
            {"id": "mono:0", "x": 0.0, "y": 0.5},
            {"id": "pair:0", "x": 1.0, "y": 0.5, "group": "pair:0"},
            {"id": "pair:1", "x": 1.0, "y": 0.5, "group": "pair:0"},
        ]
        room = {"version": 1, "enabled": True, "speakers": speakers, "tracks": [
            {"sound_id": 5, "x": 1.0, "y": 0.5}, {"sound_id": 6, "x": 0.5, "y": 0.5},
        ]}
        pair = RoomGains.from_snapshot(room, "pair", 2)
        mono = RoomGains.from_snapshot(room, "mono", 1)
        # On the speaker: both of its channels, nothing elsewhere, unit power.
        np.testing.assert_allclose(pair.tracks["5"], [1 / np.sqrt(2)] * 2)
        np.testing.assert_allclose(mono.tracks["5"], [0])
        # Halfway: the pair is one speaker, so it gets half the power, not two
        # thirds as two coincident channels would.
        np.testing.assert_allclose(mono.tracks["6"], [1 / np.sqrt(2)])
        np.testing.assert_allclose(pair.tracks["6"], [0.5, 0.5])
        total = np.concatenate([pair.tracks["6"], mono.tracks["6"]])
        self.assertAlmostEqual(float(np.linalg.norm(total)), 1.0, places=6)
        with self.assertRaises(ValueError):
            RoomGains.from_snapshot({**room, "speakers": [{**speakers[1], "group": 3}]}, "pair", 2)

    def test_empty_room_is_silent_and_old_or_disabled_rooms_use_local_mixer(self):
        for room in (None, {"version": 2}, {"enabled": False, "version": 1}):
            self.assertIsNone(RoomGains.from_snapshot(room, "front", 2))
        room = {**snapshot([]), "speakers": []}
        np.testing.assert_equal(RoomGains.from_snapshot(room, "front", 2).centre, [0, 0])

    def test_two_layers_route_independently_and_layout_edits_ramp_over_blocks(self):
        room = snapshot([
            {"sound_id": 1, "x": 0, "y": 0.5}, {"sound_id": 2, "x": 1, "y": 0.5}
        ])
        panner = RoomPanner(1000, SpeakerLayout(2, "stereo", "high"))
        local = Mock()
        local.render.side_effect = lambda _, n: (np.zeros((n, 2)), np.zeros(n))

        def render(n, snap):
            plan = RoomGains.from_snapshot(snap, "front", 2)
            sources = [{"sound_id": key, "signal": np.full((n, 1), level, np.float32)}
                       for key, level in [("1", 0.5), ("2", 0.25)]]
            return panner.render(sources, n, plan, local)[0]

        render(100, room)
        np.testing.assert_allclose(render(1, room)[0], [0.5, 0.25])
        room["tracks"][0]["x"] = 1
        a = render(40, room)
        b = render(40, room)
        self.assertGreater(a[0, 0], 0.49)
        self.assertLess(a[-1, 0], a[0, 0])
        np.testing.assert_allclose(b[-1], [0, 0.75])
        fade_out = render(100, None)
        self.assertGreater(fade_out[0, 1], 0.73)
        np.testing.assert_equal(fade_out[-1], [0, 0])
        self.assertIsNone(panner.previous)

    def test_sweep_is_constant_power_and_late_join_uses_shared_phase(self):
        room = {
            "version": 1, "enabled": True,
            "speakers": [{"id": "left:0", "x": 0, "y": .5},
                         {"id": "right:0", "x": 1, "y": .5}],
            "tracks": [{"sound_id": 5, "x": 0, "y": .5, "motion": {
                "start": {"x": 0, "y": .5}, "end": {"x": 1, "y": .5},
                "start_at": 101., "seconds": 6.,
            }}],
        }
        left, right = (RoomGains.from_snapshot(room, key, 1) for key in ("left", "right"))
        local = Mock()
        local.render.side_effect = lambda _, n: (np.zeros((n, 1)), np.zeros(n))

        def render(panner, plan, at, n=100):
            sources = [{"sound_id": "5", "signal": np.ones((n, 1), np.float32)}]
            return panner.render(sources, n, plan, local, server_time=at)[0][:, 0]

        left_panner = RoomPanner(1000, SpeakerLayout(1, "mono", "high"))
        right_panner = RoomPanner(1000, SpeakerLayout(1, "mono", "high"))
        self.assertAlmostEqual(render(left_panner, left, 100)[-1], 1.0)
        # Bring the second device in halfway through the motion.
        right_panner.blend = 1.0  # Test routing after the normal entry fade.
        a, b = render(left_panner, left, 104), render(right_panner, right, 104)
        np.testing.assert_allclose([a[0], b[0]], [2**-.5, 2**-.5], atol=1e-6)
        np.testing.assert_allclose(a*a + b*b, 1.0, atol=1e-6)
        self.assertGreater(b[-1], b[0])
        np.testing.assert_allclose(render(right_panner, right, 108), 1.0)
        np.testing.assert_allclose(render(left_panner, left, 108), 0.0)

    def test_cyclic_paths_wrap_without_resetting_or_jumping(self):
        room = snapshot([{"sound_id": 5, "x": 0, "y": .5}])
        track = room["tracks"][0]
        point = dict(x=0, y=.5)
        track["behavior"] = {"start": point, "end": dict(x=1, y=.5), "mode": "pingpong",
                             "start_at": 100, "seconds": 3}
        plan = RoomGains.from_snapshot(room, "front", 2)
        motion = plan.sweeps["5"]
        np.testing.assert_allclose(motion.gains(103, 1, 1000), [[0, 1]])
        np.testing.assert_allclose(motion.gains(106, 1, 1000), [[1, 0]])
        np.testing.assert_allclose(motion.gains(100.5, 5, 1000), motion.gains(106.5, 5, 1000))
        track["behavior"] = {"points": [point, dict(x=1, y=.5), dict(x=.5, y=1)],
                             "mode": "loop", "start_at": 100, "seconds": 6}
        loop = RoomGains.from_snapshot(room, "front", 2).sweeps["5"]
        np.testing.assert_allclose(loop.gains(106, 1, 1000), [[1, 0]])
        np.testing.assert_allclose(loop.gains(105.9999, 1, 1000), [[1, 0]], atol=.012)

    def test_speaker_drift_keeps_all_groups_audible_and_matches_across_clients(self):
        room = snapshot([{"sound_id": 5, "x": 0, "y": .5, "behavior": {
            "mode": "shuffle", "start_at": 100, "seconds": 2, "seed": 45,
        }}])
        room["speakers"][0]["group"] = "pair"
        room["speakers"][1]["group"] = "pair"
        left = RoomGains.from_snapshot(room, "front", 2).sweeps["5"]
        room["speakers"].reverse()
        right = RoomGains.from_snapshot(room, "back", 1).sweeps["5"]
        result = np.concatenate([left.gains(100, 4000, 1000), right.gains(100, 4000, 1000)], axis=1)
        np.testing.assert_allclose(np.sum(result**2, axis=1), 1, atol=1e-6)
        np.testing.assert_allclose(result[:, 0], result[:, 1])
        self.assertTrue(np.all(result > 0))
        self.assertGreater(np.ptp(result[:, 2]), .01)
        self.assertGreater(np.ptp(result[:, 0]), .01)
        np.testing.assert_allclose(right.gains(103.8, 1, 1000), result[3800:3801, 2:])
        np.testing.assert_allclose(right.gains(103.8, 1, 1000), right.gains(103.8 + 257*2, 1, 1000))

    def test_outputs_keep_identity_across_runs_and_exclude_lfe(self):
        layout = SpeakerLayout(6, "vbap", "high", positional=list(range(6)), lfe_channels=[3])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}, clear=True):
            with ThreadPoolExecutor(4) as threads:
                peers = list(threads.map(lambda _: speaker_presence("Speakers", layout), range(4)))
            first = peers[0]
            self.assertEqual(peers, [first] * 4)
            self.assertNotEqual(speaker_presence("Second output", layout)["instance_id"], first["instance_id"])
            with patch.dict(os.environ, {"COSOUND_INSTANCE_ID": first["instance_id"], "COSOUND_SPEAKER_NAME": "Gallery"}):
                renamed = speaker_presence("Changed output", layout)
        self.assertEqual(renamed, {**first, "name": "Gallery"})
        self.assertEqual(first["channels"], [0, 1, 2, 4, 5])

    def test_limiting_an_interface_to_stereo_excludes_unopened_sub_channels(self):
        device = OutputDevice(None, "5.1 system", 2, 48000, "Test", lfe_channels=[3])
        layout = infer_layout(device)
        self.assertEqual(layout.lfe_channels, [])
        self.assertIsNone(RoomPanner(48000, layout).sub_filter)

    def test_presence_is_authenticated_and_posts_output_indices(self):
        payload = {"instance_id": "test", "channels": [0, 1], "name": "Gallery"}
        with patch("app.client.urllib.request.urlopen") as request:
            announce_speakers("test-token", payload)
        req = request.call_args.args[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertTrue(req.full_url.endswith("/spatial/presence"))
        self.assertEqual(req.get_header("X-api-key"), "test-token")
        self.assertEqual(json.loads(req.data), payload)
