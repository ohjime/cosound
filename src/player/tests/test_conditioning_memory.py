"""The buffer-reuse path preserves the existing conditioned samples."""
import numpy as np
import pytest
import soundfile as sf

from app import conditioning as c


def _reference(data, rate, target):
    data = c._resample(data, rate, target)
    f = np.fft.rfftfreq(len(data), 1 / target)
    ramp = np.clip((f - c.HF_SHELF_LO) / (c.HF_SHELF_HI - c.HF_SHELF_LO), 0.0, 1.0)
    gain = 1.0 + (10 ** (c.HF_SHELF_DB / 20.0) - 1.0) * (0.5 - 0.5 * np.cos(np.pi * ramp))
    filtered = np.empty_like(data)
    for ch in range(data.shape[1]):
        filtered[:, ch] = np.fft.irfft(np.fft.rfft(data[:, ch]) * gain, len(data))
    frames = int(target * c.LOOP_XFADE_MS / 1000.0)
    if frames >= 2 and len(filtered) >= 4 * frames:
        fade = np.linspace(0, 1, frames, dtype=np.float32)[:, None]
        head = filtered[-frames:] * (1.0 - fade) + filtered[:frames] * fade
        filtered = np.concatenate([head, filtered[frames:-frames]], axis=0)
    import pyloudnorm
    loud = pyloudnorm.Meter(target).integrated_loudness(filtered)
    if np.isfinite(loud) and loud > -120:
        gain = 10 ** ((c.TARGET_LUFS - loud) / 20.0)
    else:
        gain = (10 ** (c.TARGET_LUFS / 20.0)) / (float(np.sqrt(np.mean(np.square(filtered)))) or 1e-9)
    filtered = filtered * gain
    peak = float(np.max(np.abs(filtered)))
    if peak > c.PEAK_CEILING:
        filtered = filtered * (c.PEAK_CEILING / peak)
    return filtered.astype(np.float32)


@pytest.mark.parametrize("rate,channels,length,signal", [
    (48000, 2, 48001, "noise"),
    (44100, 1, 44103, "noise"),
    (29794, 2, 29794, "click"),
    (48000, 2, 24000, "silence"),
])
def test_conditioned_output_bit_identical(tmp_path, rate, channels, length, signal):
    if signal == "noise":
        data = np.random.default_rng(708).normal(0, 0.1, (length, channels)).astype(np.float32)
    else:
        data = np.zeros((length, channels), dtype=np.float32)
        if signal == "click":
            data[length - 10] = 1
    src, dest = tmp_path / "source.wav", tmp_path / "conditioned.wav"
    sf.write(src, data, rate, subtype="FLOAT")
    c.condition_file(str(src), str(dest), 48000)
    output, out_rate = sf.read(dest, dtype="float32", always_2d=True)
    assert out_rate == 48000
    np.testing.assert_array_equal(output, _reference(data, rate, 48000))


def test_short_loop_and_peak_limit_reuse_owned_audio():
    data = np.array([[-9.0, 0.25], [1.0, 0.5]], dtype=np.float32)
    assert c._loop_crossfade(data, 48000) is data
    assert c._normalize(data, 48000, 0) is data
    assert abs(float(data.min()) + c.PEAK_CEILING) < 1e-7
