import unittest

import numpy as np

from app.layout import SpeakerLayout
from app.reverb import FDNReverb
from app.room import RoomGains, RoomPanner
from app.spatial import make_renderer


class TrackReverbTests(unittest.TestCase):
    def test_sends_scale_each_track_independently_including_room_crossfades(self):
        frames, fs = 1024, 48000
        a = np.random.default_rng(1).normal(size=(frames, 2)).astype(np.float32)
        b = np.random.default_rng(2).normal(size=(frames, 1)).astype(np.float32)
        layers = [{"signal": a, "sound_id": "1"}, {"signal": b, "sound_id": "2"}]
        layouts = [
            SpeakerLayout(1, "upmix", "high"),
            SpeakerLayout(2, "stereo", "high"),
            SpeakerLayout(3, "upmix", "low"),
            SpeakerLayout(3, "vbap", "high", [0, 1], [-45.0, 45.0], [2]),
        ]
        for layout in layouts:
            with self.subTest(layout=layout):
                def render(sources):
                    gains = np.zeros(layout.channels, dtype=np.float32)
                    gains[0] = 0.6
                    plan = RoomGains(gains, {})
                    panner = RoomPanner(fs, layout)
                    renderer = make_renderer(layout, fs)
                    return [
                        panner.render(sources, frames, routing, renderer)
                        for routing in (None, plan, plan, plan, plan, None)
                    ]

                unmodified = render(layers)
                only_b = render([layers[1]])
                edited = render([{**layers[0], "reverb_send": 0.0},
                                 {**layers[1], "reverb_send": 0.25}])
                for (original_dry, _), (_, b_send), (dry, send) in zip(unmodified, only_b, edited):
                    np.testing.assert_array_equal(dry, original_dry)
                    np.testing.assert_allclose(send, 0.25 * b_send, atol=1e-6)
                    if layout.lfe_channels:
                        self.assertGreater(np.max(np.abs(dry[:, 2])), 0.01)

    def test_bypass_silences_existing_tail_and_clears_it_before_reenable(self):
        reverb = FDNReverb(2, 48000)
        loud = np.random.default_rng(5).normal(size=48000).astype(np.float32)
        self.assertGreater(np.max(np.abs(reverb.process(loud))), 0)
        fade = reverb.process(loud, enabled=False)
        self.assertGreater(np.max(np.abs(fade[:2400])), 0)
        np.testing.assert_array_equal(fade[2400:], 0)
        np.testing.assert_array_equal(reverb.process(loud, enabled=False), 0)
        np.testing.assert_array_equal(reverb.process(np.zeros_like(loud)), 0)
        self.assertGreater(np.max(np.abs(reverb.process(loud))), 0)
        reverb.set_amount(0)
        np.testing.assert_array_equal(reverb.process(loud), 0)
