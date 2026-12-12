"""Disk-backed, bounded-memory conditioning for small receivers.

The FIR shelf approximates the legacy zero-phase shelf. It does not change
loop length. A separate cache namespace prevents mixing these artifacts with
legacy results. Only small windows, not entire tracks, are decoded into RAM.
"""
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

import numpy as np
import soundfile as sf

BLOCK = 32768
HALF_TAPS = 256


def _writer(path, rate, channels):
    return sf.SoundFile(path, "w", rate, channels, format="WAV", subtype="FLOAT")


def _resample_to_disk(source, path, rate):
    from soxr import ResampleStream

    with sf.SoundFile(source) as reader:
        if reader.frames <= 0:
            raise ValueError("Empty source audio")
        stream = None
        if reader.samplerate != rate:
            stream = ResampleStream(reader.samplerate, rate, reader.channels, dtype="float32")
        with _writer(path, rate, reader.channels) as writer:
            for block in reader.blocks(blocksize=BLOCK, dtype="float32", always_2d=True):
                if not np.isfinite(block).all():
                    raise ValueError("Nonfinite source audio")
                if stream is not None:
                    block = stream.resample_chunk(block, last=reader.tell() >= reader.frames)
                writer.write(block)
            if not writer.frames:
                raise ValueError("No resampled audio")
        return reader.channels


def _shelf_kernel(rate):
    from app.conditioning import HF_SHELF_DB, HF_SHELF_HI, HF_SHELF_LO

    n = 8192
    frequencies = np.fft.rfftfreq(n, 1 / rate)
    ramp = np.clip((frequencies - HF_SHELF_LO) / (HF_SHELF_HI - HF_SHELF_LO), 0, 1)
    gain = 1 + (10 ** (HF_SHELF_DB / 20) - 1) * (0.5 - 0.5 * np.cos(np.pi * ramp))
    circular = np.fft.irfft(gain, n)
    taps = np.r_[circular[-HALF_TAPS:], circular[:HALF_TAPS + 1]]
    taps *= np.hanning(len(taps))
    return (taps / taps.sum()).astype(np.float32)[:, None]


def _read_wrapped(reader, start, count):
    # A centered convolution needs halo on both sides. Wrap at the original
    # source boundary to match the legacy FFT's periodic edge semantics.
    start %= reader.frames
    chunks = []
    while count:
        take = min(count, reader.frames - start)
        reader.seek(start)
        chunks.append(reader.read(take, dtype="float32", always_2d=True))
        count -= take
        start = 0
    return chunks[0] if len(chunks) == 1 else np.concatenate(chunks)


def _filter_to_disk(source, path, rate):
    from scipy.signal import fftconvolve

    taps = _shelf_kernel(rate)
    with sf.SoundFile(source) as reader, _writer(path, rate, reader.channels) as writer:
        for start in range(0, reader.frames, BLOCK):
            length = min(BLOCK, reader.frames - start)
            if reader.frames < 16:
                writer.write(reader.read(length, dtype="float32", always_2d=True))
            else:
                padded = _read_wrapped(reader, start - HALF_TAPS, length + 2 * HALF_TAPS)
                writer.write(fftconvolve(padded, taps, mode="valid", axes=0))


def _loop_blocks(reader, rate):
    from app.conditioning import LOOP_XFADE_MS

    cross = int(rate * LOOP_XFADE_MS / 1000)
    if cross < 2 or reader.frames < 4 * cross:
        reader.seek(0)
        yield from reader.blocks(blocksize=BLOCK, dtype="float32", always_2d=True)
        return
    reader.seek(reader.frames - cross)
    tail = reader.read(cross, dtype="float32", always_2d=True)
    reader.seek(0)
    head = reader.read(cross, dtype="float32", always_2d=True)
    fade = np.linspace(0, 1, cross, dtype=np.float32)[:, None]
    yield tail * (1 - fade) + head * fade
    yield from reader.blocks(frames=reader.frames - 2 * cross, blocksize=BLOCK,
                             dtype="float32", always_2d=True)


def _measure_and_spool(source, spool, rate):
    from scipy.signal import lfilter
    from pyloudnorm import Meter

    meter = Meter(rate)
    hop = round(rate * meter.block_size * (1.0 - meter.overlap))
    window = round(rate * meter.block_size)
    zero = -0.691
    absolute_gate = 10 ** ((-70 - zero) / 10)
    total_samples = 0
    sum_sq = peak = 0.0
    count_abs = 0
    sum_abs = 0.0
    with sf.SoundFile(source) as reader, _writer(spool, rate, reader.channels) as writer, TemporaryFile(
        dir=Path(spool).parent,
    ) as gates:
        channels = reader.channels
        weighted = np.array([1, 1, 1, 1.41, 1.41])[:channels]
        filters = list(meter._filters.values()) if channels <= 5 and hop > 0 else []
        states = [np.zeros((max(len(f.a), len(f.b)) - 1, channels)) for f in filters]
        carry = np.empty((0, channels), dtype=np.float32)

        def save_energy(power):
            nonlocal sum_abs, count_abs
            energy = float(np.sum(weighted * np.sum(power, axis=0, dtype=np.float64)) / window)
            if energy >= absolute_gate:
                gates.write(np.float64(energy).tobytes())
                sum_abs += energy
                count_abs += 1

        for block in _loop_blocks(reader, rate):
            writer.write(block)
            total_samples += block.size
            sum_sq += float(np.sum(np.square(block), dtype=np.float64))
            peak = max(peak, float(np.max(np.abs(block))))
            if not filters:
                continue
            filtered = block
            for i, f in enumerate(filters):
                values, states[i] = lfilter(f.b, f.a, filtered, axis=0, zi=states[i])
                filtered = (values * f.passband_gain).astype(np.float32)
            power = np.concatenate((carry, np.square(filtered)), axis=0)
            start = 0
            while start + window <= len(power):
                save_energy(power[start : start + window])
                start += hop
            carry = power[start:].copy()
        # Match the reference meter's rounding of its final partial window.
        if filters and total_samples // channels >= window and len(carry) >= window - hop // 2:
            save_energy(carry)
        loudness = None
        if count_abs:
            relative_gate = sum_abs / count_abs * 0.1
            gates.seek(0)
            total = 0.0
            count = 0
            while raw := gates.read(8 * 4096):
                values = np.frombuffer(raw, dtype=np.float64)
                keep = values[(values > absolute_gate) & (values > relative_gate)]
                total += float(keep.sum())
                count += len(keep)
            if count:
                loudness = zero + 10 * np.log10(total / count)
    if not total_samples:
        raise ValueError("No samples to condition")
    return peak, np.sqrt(sum_sq / total_samples), loudness


def render(source, target, rate, target_lufs, hf_shelf):
    """Render one file on this receiver into an isolated, same-disk temp dir."""
    from app.conditioning import PEAK_CEILING

    with TemporaryDirectory(prefix=".condition-", dir=Path(target).parent) as temp:
        temp = Path(temp)
        decoded = temp / "decoded.wav"
        channels = _resample_to_disk(source, decoded, rate)
        if hf_shelf:
            filtered = temp / "filtered.wav"
            _filter_to_disk(decoded, filtered, rate)
            decoded.unlink()
        else:
            filtered = decoded
        loop = temp / "loop.wav"
        peak, rms, loudness = _measure_and_spool(filtered, loop, rate)
        filtered.unlink()
        if loudness is not None:
            gain = 10 ** ((target_lufs - loudness) / 20)
        else:
            gain = 10 ** (target_lufs / 20) / (rms or 1e-9)
        if peak:
            gain = min(gain, PEAK_CEILING / peak)
        with sf.SoundFile(loop) as reader, _writer(target, rate, channels) as writer:
            for block in reader.blocks(blocksize=BLOCK, dtype="float32", always_2d=True):
                writer.write(block * gain)
