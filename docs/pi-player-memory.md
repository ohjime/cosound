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
