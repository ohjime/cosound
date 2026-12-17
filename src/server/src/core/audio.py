"""Baking a new sound's loop check into the file cosound keeps.

An artist checks a new sound on the LIBRARY card before saving it: it plays
back to back, one copy, while they crop it, crossfade its seam and level it.
Saving makes all three permanent here, in the file itself, so the stored sound
is a loop that runs from its end straight back into its start — it repeats
without a join wherever it is played, with nothing left for a player to apply.

In order:

  1. trim   — keep [trim_start, trim_end] of the upload;
  2. fold   — lay the last `loop_crossfade` seconds over the first, the head
              fading in as the tail fades out, and drop them from the end. This
              is exactly what the web engine does live while the artist listens
              (the same equal-power curves, on passes overlapping by the fade),
              and the same fold the venue player makes with a fixed 50 ms;
  3. level  — move it to the loudness the artist chose, capped at ±24 dB and
              so its loudest sample stays under -1 dBFS;
  4. encode — FLAC, always. It is lossless and knows its exact length; an MP3
              carries encoder delay and padding that would put a gap in the
              seam at every repeat.

The loudness is the engine's reading of the trimmed region, posted with the
files. It is what the artist heard the level against, and measuring it again
here would need a K-weighting filter the server does not otherwise carry; the
two caps are enforced here regardless of what is posted.

Only the selected region needs decoding. Input and output both stream in blocks,
including the byte-for-byte copy of an untouched FLAC.
"""

import math
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import PurePath
from shutil import copyfileobj
from tempfile import TemporaryFile

import numpy as np
import soundfile as sf
from django.conf import settings
from django.core.files.base import File

# Where a new sound is levelled to unless the artist nudges it: the venue
# player's conditioning target (src/player conditioning.py TARGET_LUFS), and the
# web engine's DEFAULT_LOUDNESS_TARGET.
HOUSE_LOUDNESS_LUFS = -20.0
# How far either way an artist may nudge it (LOUDNESS_NUDGE_LU in the engine).
LOUDNESS_NUDGE_LU = 6.0
# The most levelling may move a sound, either way (LOUDNESS_GAIN_LIMIT_DB).
GAIN_LIMIT_DB = 24.0
# The loudest a sample may end up (PEAK_CEILING_DB in the engine).
PEAK_CEILING_DBFS = -1.0
# The shortest crop a sound may be left with (MIN_REGION_SECONDS).
MIN_REGION_SECONDS = 0.25
# Anything under this is no gain at all, and not worth re-encoding a FLAC for.
UNITY_DB = 0.05

BLOCK_FRAMES = 65_536
# Subtypes worth keeping 24 bits of; anything else is written at 16.
DEEP_SUBTYPES = {"PCM_24", "PCM_32", "FLOAT", "DOUBLE"}


@dataclass(frozen=True)
class BakedSound:
    content: File
    duration: float
    trim_start: float
    trim_end: float
    loop_crossfade: float
    loudness_lufs: float | None
    loudness_gain_db: float


def crop_seconds(total, trim_start=0.0, trim_end=None):
    """The kept region of a file `total` seconds long, as (start, end).

    The engine's cropRegion, so the bake keeps what the artist heard kept: a
    start dragged past its end backs off to leave MIN_REGION_SECONDS, and an end
    past the file is the end of the file.
    """
    total = max(0.0, float(total))
    shortest = min(MIN_REGION_SECONDS, total)
    end = total if trim_end is None else min(total, max(0.0, float(trim_end)))
    start = min(max(0.0, float(trim_start or 0.0)), max(0.0, end - shortest))
    return start, max(end, start + shortest)


def checked_crop(frames, rate, channels, trim_start, trim_end):
    """Resolve the engine crop to frames before decoding, in both form and bake.

    Limit the *kept* region so a longer source can still be trimmed. At the
    receiver's 48 kHz, stereo float32 needs 384,000 bytes per second. Also
    bound the source rate and channel count for the decoder and resampler.
    """
    if channels not in (1, 2) or not 8_000 <= rate <= 96_000:
        raise ValueError("Choose mono or stereo audio sampled at 8–96 kHz.")
    if frames <= 0:
        raise ValueError("Sound cannot be empty.")
    start_s, end_s = crop_seconds(frames / rate, trim_start, trim_end)
    start, end = round(start_s * rate), min(frames, round(end_s * rate))
    if end - start > settings.SOUND_MAX_SECONDS * rate:
        raise ValueError(f"Trim the sound to {settings.SOUND_MAX_SECONDS} seconds or less.")
    return start, end


def level_gain_db(loudness, target, peak):
    """The gain that moves `loudness` to `target`, within both caps.

    Zero when there is no reading to go on. `peak` is the loudest sample of
    what is being levelled, linear, so the result never lifts it past
    PEAK_CEILING_DBFS.
    """
    if loudness is None or target is None or not math.isfinite(loudness):
        return 0.0
    gain = max(-GAIN_LIMIT_DB, min(GAIN_LIMIT_DB, float(target) - float(loudness)))
    if peak > 0:
        gain = min(gain, PEAK_CEILING_DBFS - 20 * math.log10(peak))
    return gain


def _read(sound, frame, count):
    """Read a complete block from the selected region, rejecting corrupt audio."""
    sound.seek(frame)
    block = sound.read(count, dtype="float32", always_2d=True)
    if block.shape[0] != count or not np.isfinite(block).all():
        raise ValueError("Invalid audio samples.")
    return block


def _blocks(sound, start, end, fold):
    """The baked file's samples, before levelling, a block at a time.

    First the seam — the region's head fading in over its tail fading out, the
    same sin/cos pair the engine's FADE_IN / FADE_OUT curves are — then the rest
    of the region up to where that tail began.
    """
    for offset in range(0, fold, BLOCK_FRAMES):
        count = min(BLOCK_FRAMES, fold - offset)
        head = _read(sound, start + offset, count)
        tail = _read(sound, end - fold + offset, count)
        phase = (np.arange(offset, offset + count, dtype=np.float64) / fold)[:, None]
        phase *= math.pi / 2
        yield (head * np.sin(phase) + tail * np.cos(phase)).astype(np.float32)
    for offset in range(start + fold, end - fold, BLOCK_FRAMES):
        yield _read(sound, offset, min(BLOCK_FRAMES, end - fold - offset))


def bake_sound(
    upload,
    *,
    trim_start=0.0,
    trim_end=None,
    loop_crossfade=0.0,
    loudness=None,
    target=HOUSE_LOUDNESS_LUFS,
):
    """Trim, fold and level an uploaded sound, and encode it as FLAC.

    The form checks upload size and format. Recheck the crop against the actual
    decoder here. The caller must close baked.content after storage has read it.
    """
    upload.seek(0)
    name = getattr(upload, "name", None)
    stem = PurePath(name).stem if isinstance(name, str) else "sound"
    with ExitStack() as cleanup, sf.SoundFile(upload) as sound:
        rate = sound.samplerate
        start, end = checked_crop(sound.frames, rate, sound.channels, trim_start, trim_end)
        fade = min((end - start) / rate, max(0.0, float(loop_crossfade or 0.0)))
        fold = min(round(fade * rate), (end - start) // 2)

        peak = 0.0
        for block in _blocks(sound, start, end, fold):
            if block.size:
                peak = max(peak, float(np.max(np.abs(block))))
        gain_db = level_gain_db(loudness, target, peak)

        buffer = cleanup.enter_context(TemporaryFile())
        untouched = start == 0 and end == sound.frames and fold == 0 and abs(gain_db) < UNITY_DB
        if untouched and sound.format == "FLAC":
            upload.seek(0)
            copyfileobj(upload, buffer, length=64 * 1024)
        else:
            subtype = "PCM_24" if sound.subtype in DEEP_SUBTYPES else "PCM_16"
            scale = np.float32(10 ** (gain_db / 20))
            with sf.SoundFile(
                buffer,
                mode="w",
                samplerate=rate,
                channels=sound.channels,
                format="FLAC",
                subtype=subtype,
            ) as out:
                for block in _blocks(sound, start, end, fold):
                    out.write(block * scale)
        buffer.seek(0)
        content = File(buffer, name=f"{stem}.flac")
        cleanup.pop_all()  # The caller now owns the temporary file.

    return BakedSound(
        content=content,
        duration=(end - start - fold) / rate,
        trim_start=start / rate,
        trim_end=end / rate,
        loop_crossfade=fold / rate,
        loudness_lufs=None if loudness is None else float(loudness) + gain_db,
        loudness_gain_db=gain_db,
    )
