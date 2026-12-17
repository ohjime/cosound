"""Card upload limits and peak Python heap while baking a full-length loop."""

import io
import tracemalloc
from tempfile import TemporaryFile

import numpy as np
import soundfile as sf
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from PIL import Image

from core.audio import bake_sound
from core.validators import SOUND_MAX_BYTES
from library.forms import ARTWORK_MAX_BYTES, NewSoundForm


def recording(rate=8_000, channels=2, seconds=3, sample=0.2):
    data = io.BytesIO()
    sf.write(data, np.full((rate * seconds, channels), sample), rate, format="WAV", subtype="FLOAT")
    return SimpleUploadedFile("field.wav", data.getvalue(), content_type="audio/wav")


class UploadLimits(SimpleTestCase):
    def form(self, audio, **values):
        return NewSoundForm({"title": "Rain", **values}, {"file": audio}, artwork_required=False)

    def test_file_size_and_format(self):
        large = recording()
        large.size = SOUND_MAX_BYTES + 1
        invalid = SimpleUploadedFile("field.wav", b"not audio", content_type="audio/wav")
        for audio, message in (
            (large, "50 MB"),
            (invalid, "audio file"),
            (recording(channels=3), "mono or stereo"),
            (recording(rate=4_000), "8–96 kHz"),
            (recording(rate=192_000, seconds=1), "8–96 kHz"),
        ):
            with self.subTest(message=message):
                self.assertIn(message, self.form(audio).errors["file"][0])

    def test_optional_artwork_still_requires_a_valid_image_within_budget(self):
        data = io.BytesIO()
        Image.new("RGB", (3, 3)).save(data, "PNG")
        large = SimpleUploadedFile("art.png", data.getvalue())
        large.size = ARTWORK_MAX_BYTES + 1
        for art in (large, SimpleUploadedFile("art.png", b"broken")):
            form = NewSoundForm(
                {"title": "Rain"}, {"file": recording(), "art": art}, artwork_required=False
            )
            self.assertIn("art", form.errors)

    @override_settings(SOUND_MAX_SECONDS=2)
    def test_trim_is_allowed_before_the_duration_check_but_the_fade_is_not(self):
        audio = recording()
        for values in ({}, {"loop_crossfade": 1}, {"trim_start": 0.999, "trim_end": 5}):
            with self.subTest(values=values):
                self.assertIn("Trim the sound to 2 seconds", self.form(audio, **values).errors["file"][0])
        with self.assertRaisesRegex(ValueError, "Trim"):
            bake_sound(audio)
        self.assertTrue(self.form(audio, trim_start=1).is_valid())
        baked = bake_sound(audio, trim_start=1)
        with baked.content:
            self.assertEqual(baked.duration, 2)
            self.assertEqual(sf.info(baked.content).frames, 16_000)

    def test_rejects_nonfinite_audio_during_decode(self):
        with self.assertRaisesRegex(ValueError, "Invalid audio"):
            bake_sound(recording(sample=np.nan))


@override_settings(SOUND_MAX_SECONDS=180)
class BakeMemory(SimpleTestCase):
    def measured_bake(self, audio, **values):
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            baseline = tracemalloc.get_traced_memory()[0]
            baked = bake_sound(audio, **values)
            peak = tracemalloc.get_traced_memory()[1] - baseline
        finally:
            if not tracing:
                tracemalloc.stop()
        self.addCleanup(baked.content.close)
        self.assertEqual(baked.content.tell(), 0)
        self.assertGreater(baked.content.size, 28 * 1024**2)
        self.assertLess(peak, 12 * 1024**2)
        return baked

    def test_full_length_stereo_encode_and_untouched_copy_use_block_sized_memory(self):
        # A repeated second of noise compresses poorly enough to expose any
        # whole-FLAC copy. Generate on disk before tracing the bake itself.
        noise = np.random.default_rng(17).integers(-20_000, 20_000, (48_000, 2), dtype=np.int16)
        with TemporaryFile() as source:
            with sf.SoundFile(source, "w", 48_000, 2, format="WAV") as writer:
                for _ in range(180):
                    writer.write(noise)
            encoded = self.measured_bake(source, loop_crossfade=2)
        self.assertEqual(encoded.duration, 178)
        copied = self.measured_bake(encoded.content)
        self.assertEqual(copied.content.size, encoded.content.size)
