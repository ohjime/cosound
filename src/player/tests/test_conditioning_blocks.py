from pathlib import Path

import numpy as np
import pyloudnorm
import pytest
import soundfile as sf

from app import conditioning as c
from app import conditioning_blocks as blocks


@pytest.mark.parametrize("rate,channels,frames", [
    (48000, 2, 114327), (44100, 2, 175013), (29794, 1, 102897), (48000, 1, 23),
])
def test_bounded_conditioner_length_loudness_and_waveform(tmp_path, monkeypatch, rate, channels, frames):
    monkeypatch.delenv("COSOUND_BLOCK_CONDITIONING", raising=False)
    rng = np.random.default_rng(25)
    t = np.arange(frames) / rate
    # Exercise both the passband and shelf alongside a level change across blocks.
    signal = 0.13 * np.sin(2 * np.pi * 430 * t) + 0.03 * np.sin(2 * np.pi * 14400 * t)
    data = signal[:, None] + 0.025 * rng.standard_normal((frames, channels))
    data[:frames // 3] *= 0.2
    source, dest = tmp_path / "in.wav", tmp_path / "out.wav"
    sf.write(source, data, rate, subtype="FLOAT")
    c.condition_file(str(source), str(dest), 48000)
    expected, fs = sf.read(dest, always_2d=True, dtype="float32")

    monkeypatch.setenv("COSOUND_BLOCK_CONDITIONING", "1")
    new = c.condition_file(str(source), str(dest), 48000)
    actual, got_fs = sf.read(new, always_2d=True, dtype="float32")
    assert fs == got_fs == 48000 and actual.shape == expected.shape
    assert new != str(dest)
    assert np.max(np.abs(actual)) <= c.PEAK_CEILING + 1e-6
    assert np.isfinite(actual).all()
    if frames > 24000:
        meter = pyloudnorm.Meter(48000)
        assert abs(meter.integrated_loudness(actual) - meter.integrated_loudness(expected)) <= 0.10
        assert np.sqrt(np.mean(np.square(actual - expected))) < 0.001

    old_time = Path(new).stat().st_mtime_ns
    assert c.condition_file(str(source), str(dest), 48000) == new
    assert Path(new).stat().st_mtime_ns == old_time


def test_block_conditioner_fails_without_publishing_partial_wav(tmp_path, monkeypatch):
    monkeypatch.setenv("COSOUND_BLOCK_CONDITIONING", "1")
    src = tmp_path / "source.wav"
    sf.write(src, np.array([np.nan] * 100, dtype=np.float32), 48000, subtype="FLOAT")
    with pytest.raises(ValueError, match="Nonfinite"):
        c.condition_file(str(src), str(tmp_path / "out.wav"), 48000)
    assert {p.name for p in tmp_path.iterdir()} == {"source.wav"}


def test_shelf_is_flat_in_midrange_and_hits_high_cut():
    taps = blocks._shelf_kernel(48000)[:, 0]
    spectrum = np.abs(np.fft.rfft(taps, 48000))
    assert spectrum[1000] == pytest.approx(1.0, abs=1e-5)
    assert spectrum[18000] == pytest.approx(10 ** (-3 / 20), abs=1e-5)
