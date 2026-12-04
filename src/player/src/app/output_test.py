"""The signal the admin room map's Test button plays on one output channel.

Pulsed pink noise is the usual speaker-identification signal: broadband sound
is the easiest to localise, and the on/off rhythm stands out from an ambient
soundscape that may itself be noise-like (rain, wind, surf).
"""

import numpy as np

from app.chime import chime_loudness


OUTPUT_TEST_BURSTS = 4
OUTPUT_TEST_ON_SECONDS = 0.3
OUTPUT_TEST_OFF_SECONDS = 0.2
OUTPUT_TEST_FADE_SECONDS = 0.01
# Keep the band away from subwoofer rumble and tweeter-only hiss, so the burst
# is clearly audible on any full-range speaker without stressing a driver.
OUTPUT_TEST_LOW_HZ = 100.0
OUTPUT_TEST_HIGH_HZ = 10_000.0
# Levelled like the vote chime: against the soundscape, not full scale. Three
# times the mix's average channel level (about +10 dB) stands clear of the room
# without startling it. Master volume and mute still apply on top.
OUTPUT_TEST_RMS_RATIO = 3.0
OUTPUT_TEST_PEAK_CEILING = 0.5


def output_test_burst(sample_rate):
    """Band-limited pink noise in short bursts, peak-normalised to 1.0."""
    on = round(sample_rate * OUTPUT_TEST_ON_SECONDS)
    period = on + round(sample_rate * OUTPUT_TEST_OFF_SECONDS)
    length = period * OUTPUT_TEST_BURSTS
    # A fixed seed: every press, and every machine, plays the same sound.
    white = np.random.default_rng(0).standard_normal(length)
    spectrum = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(length, 1.0 / sample_rate)
    band = (freqs >= OUTPUT_TEST_LOW_HZ) & (freqs <= OUTPUT_TEST_HIGH_HZ)
    shape = np.zeros_like(freqs)
    shape[band] = 1.0 / np.sqrt(freqs[band])
    noise = np.fft.irfft(spectrum * shape, n=length)

    fade = max(1, round(sample_rate * OUTPUT_TEST_FADE_SECONDS))
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade))
    burst = np.ones(on)
    burst[:fade] = ramp
    burst[-fade:] = ramp[::-1]
    gate = np.zeros(period)
    gate[:on] = burst
    signal = noise * np.tile(gate, OUTPUT_TEST_BURSTS)
    signal /= np.max(np.abs(signal))
    return np.ascontiguousarray(signal, dtype=np.float32)


def prepare_output_test(sample_rate):
    """The burst plus the (peak, loudness) the callback levels it with."""
    burst = output_test_burst(sample_rate)
    return burst, float(np.max(np.abs(burst))), chime_loudness(burst, sample_rate)
