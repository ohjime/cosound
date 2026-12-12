# CoSound on a 1 GB Raspberry Pi

This branch reduces temporary allocations during conditioning, without changing
the DSP, loop length, or cache format. It does not make conditioning independent
of track length: the decoder, resampling step, spectral shelf and gated loudness
meter still operate on a whole track. Do not assume a full library imports
safely on the Pi just because a short eight-track fixture does.

## Opt-in for the pilot

Set `COSOUND_ON_DEMAND_ASSETS=1` in the receiver service environment (or
pass `--on-demand-assets`). The receiver starts without scanning or preparing
the entire collection. The existing refresh worker prepares the sounds
referenced by the current mix and, where applicable, its previous mix. It
reuses valid disk caches and does not prune them in this mode. First use of a
cold track can still miss a transition; verify cache size and leave enough
time to prepare newly selected assets. The default eager startup is unchanged.

## Deployment design

- **Conditioning:** keep one background job per Pi. Prioritize assets for the
  next mix, not a full library scan while audio is playing. Longer term, use
  stateful block resampling, a verified bounded shelf, and two-pass gated
  loudness with intermediate PCM on disk. Preserve canonical frame counts,
  seam behavior, loudness and peak limiting; version the cache if the output
  changes materially. Preconditioning on the server is an alternate way to
  take this CPU and RAM load off every Pi.
- **Playback:** keep the full-quality prepared PCM on disk. A reader/producer
  outside the audio callback should fill bounded buffers keyed by absolute
  loop frame. Keep the callback free of file reads or memory-map page faults.
  Preserve wraparound, scheduled gains, glide and phase seeks. Measure missed
  buffers separately from late asset downloads. A larger catalog should use
  more disk, not imply more decoded layers in RAM.
- **Transitions:** prefetch the incoming tracks before the shared effective
  time. Mix outgoing and incoming tracks from the same full-quality buffers,
  and release outgoing buffers as soon as their gains reach zero. Size for the
  union of the two mixes: five replaced tracks can mean ten briefly active.
  At 48 kHz float32 stereo, one second of decoded audio is about 375 KiB per
  track; a one-second window for ten tracks is about 3.66 MiB of PCM, excluding
  double buffering, decoder state, and everything else. Choose the window
  from measured storage and resync latency, not from the fade length. A late
  asset should be visible in telemetry and follow explicit shared timeline
  policy; it must not shift the receiver's timeline silently.

## Hardware acceptance

Run bounded, isolated conditioning and mixer tests with five and eight layers,
first short and then with the longest venue files. Test a single replacement
and a full crossfade with incoming/outgoing overlap; add a seek and a late
arrival. Finally use the Pi's actual sound device for a sustained run with
reverb and spatial processing enabled. Record peak memory, swap, thermal
throttling, callback misses, underruns and transition readiness. The Ubuntu
or silent callback results do not certify the Pi's DAC, SD card, or Wi-Fi.

## Block conditioner experiment

Set `COSOUND_BLOCK_CONDITIONING=1` alongside on-demand asset loading to test
conditioning entirely on the receiver. No transfer of prepared audio is
involved. The receiver eventually downloads the same original URLs as before.
For each requested file, it streams decoding and resampling onto local disk,
applies a centered 513-tap shelf with periodic overlap, crossfades the loop seam,
and measures gated loudness and the peak before writing the final WAV in blocks.
Only a successfully completed WAV and signature are published. It uses a
separate `.blocks-v1.wav` cache entry, keeping legacy results intact. Ensure
space for about two decoded copies of the largest file during a render (plus
the existing cache and compressed source). Temporary artifacts are cleaned up
on normal completion or exceptions; hard kills may leave a temp directory.

The shelf is an approximation, not bit-identical with the legacy full-file
FFT. Tests check the exact canonical loop frame count, shelf gain, waveform
RMS difference, loudness, peak limiting, failure cleanup, and cache reuse.
Compare real assets and sync across receivers before enabling fleet-wide.
This only bounds conditioning memory. The mixer still retains whole decoded
loops during playback, so five long tracks and overlapping transitions must
be tested separately. There is no new dependency and neither opt-in is
required for other receivers.
