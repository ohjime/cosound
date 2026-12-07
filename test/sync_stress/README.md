# CoSound synchronization benchmark

Run on an Ubuntu host with Docker, cgroups v2, a systemd user session, curl, uv,
and the usual server dependencies. From this repository:

```sh
make sync-stress BENCH_ARGS=--quick
make sync-stress
make sync-stress BENCH_ARGS='--case 0,4,1,live --case 100,4,1,live --case 100,4,4,poll5 --warmup 70 --seconds 75'
```

Each case is **total receivers, active tracks per room, rooms, mode**. The
fourth value is `live` (2 s WS timing probes, 30 s fallback poll, and
25 s speaker-presence heartbeat on spatial builds) or `poll5` (no WS;
5 s HTTP poll to simulate a fast fallback, plus presence where supported)
or `poll30` (same fault, with the stock 30 s cadence).
The receiver identities, rooms, media references and API keys are fake.
No votes, recommendation jobs, audio downloads, audio rendering, TLS proxy
or public network traffic run. Two speaker channels are registered per
receiver on builds with spatial routing. A real Player mix gain edit
changes the timeline and sends a real Redis notification; in poll mode,
the same edit is observed by reconciliation. Startup uses a short stagger
with already known outputs, not a cold media-download storm.

The harness starts the **real** CoSound ASGI app with one Gunicorn/Uvicorn
worker, a fresh test-only PostgreSQL 16/pgvector database and disposable
Redis. It inherits no environment file or live credentials, binds to
loopback, and removes only the services it created. The app runs in a
systemd scope capped at 1 CPU and 640 MiB; the two container caps are
256 MiB and 64 MiB. This approximates the small deployment but excludes
Caddy, prediction workers and production traffic. The client generator runs
outside measured cgroups. Defaults reuse the checkout's server virtualenv,
or `SYNC_BENCH_PYTHON` can point at a compatible existing virtualenv.

Every row in `results.jsonl` records a distinct case: startup counts;
per-operation status codes, p95 latencies and mean response payload size;
sampled CPU and memory; connected sockets; and how many receivers observed
the new revision before the nominal two-second transition lead. Use 60+
seconds warmup to drain startup rate-limit history before interpreting a clean
steady-state run. Use 65+ seconds of measurement to cover group renewal.
Most runs are not enough to infer an absolute reliability limit; repeat the
interesting cases and verify on the actual network and receivers. The clock
metrics are software timing, not measured acoustic alignment.

Set `SYNC_BENCH_OUT` to a new output directory to keep raw data and logs
in a known place. Otherwise the command prints its temporary results path.
Convert raw output to CSV or Markdown like this:

```sh
python3 test/sync_stress/summarize.py /path/to/results.jsonl > results.csv
python3 test/sync_stress/summarize.py /path/to/results.jsonl --markdown
```

## Playback hardware follow-up

A loopback server test cannot measure wireless airtime, electrical/acoustic
arrival time, or player CPU. Start with four Linux receivers and cached audio,
each feeding its own wired speaker/DAC. Use the same Player token for one
room. Play a short repeated marker on every output and capture the channels
against one reference clock (a multichannel line-in is ideal; for microphones,
control for distance). Measure pairwise alignment over at least 15 minutes,
including during Wi-Fi congestion, a late join, an AP reconnect and a gain
change. Separately try four and eight active layers, and track whether output
buffers fall behind on the weakest device. A single-board Linux computer may
run the existing Python/native-audio app; a bare microcontroller would need a
different receiver implementation and its own benchmark.

Receiver-side clock and reconnect tests are documented in [receiver/README.md](receiver/README.md).
Use `python3 test/sync_stress/plot.py /path/to/results.jsonl load.svg` for a
one-room, four-track trend graph.
