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
For a fixed-total comparison of 100 receivers, use cases `100,4,1,live`
and `100,4,10,live`. The latter distributes ten receivers to each of ten
rooms and changes every active room during the measurement.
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

To profile player state reads in the isolated server, set `SYNC_BENCH_TRACE_STATE=1`.
Each `STATE_TIMING` line in `web.log` records ASGI arrival, API and view timing,
SQL execution count and cumulative seconds, and response status and timing.
SQL timing is included in the handler time. It excludes connection setup and
waiting for a worker to start the handler. Timestamps can be compared with the
mix publication time on the same host. The normal receiver schedule staggers
the first periodic check. Pass `--fixed-poll-phase` for a comparison run.

## Simultaneous receiver startup

Run three rooms of 50 receivers with one common start signal:

```sh
make sync-stress BENCH_ARGS="--case 150,4,3,live --simultaneous-player-python $PWD/src/player/.venv/bin/python"
```

The test uses the receiver's HTTP functions, WebSocket client, reconnect logic,
and clock filter. Each receiver starts its first state read and socket as soon as
its own sound list arrives. It models cached audio and skips device setup,
conditioning, and rendering. The harness issues mix changes 15, 46, and 77
seconds after launch, including when some receivers are still joining. The
`simultaneous-start.json` output records launch, HTTP outcomes, connection
status, mix revisions, and clock readiness per receiver.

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

## Receiver startup queue experiment

With `--spread 0`, all simulated receivers request entry together.
Use `--serial-startup` for a single FIFO queue across all rooms in the generator.
The worker finishes each initial manifest HTTP request (response, failure, or
client timeout) before starting the next. A failed receiver exits startup.
Results include one interval per completed request and success counts per room.
This measures client-side admission; a timed-out server handler may still be running.

To isolate the first HTTP call, run one case with `--initial-http-only`,
for example `--case 100,4,10,live --initial-http-only --serial-startup`.
Each receiver issues exactly one manifest GET. The client waits for the full
response with no deadline and makes no retries. A server error or closed
connection ends that attempt. The run waits for every attempt to finish.
`initial-requests.csv` records each receiver's player, send time, elapsed
milliseconds, HTTP status and error. Time in a client-side queue is excluded. Omitting
`--serial-startup` releases all receivers together once every request worker is ready.

To measure the server-side queue, use `--case 100,4,10,live --initial-http-only`
without client-side pacing. All rooms share one FIFO on the ASGI worker.
Requests wait before Django starts the manifest handler, and client timings
include that wait. A deployment with multiple web workers has one queue per worker.

The earlier rate-paced experiment is available separately.
Set `--join-spacing-ms 250` to have Redis assign room-specific startup slots
250 ms apart, in the order Redis processes arrivals. The harness waits for
its slot before requesting the manifest. A cancelled receiver can leave an
unused slot. Keys expire after the final slot. This prototype models admission
in the test harness. A deployed implementation would need a server endpoint
that grants slots to players before their first manifest request.

Use `--notification-jitter-ms 100 --latency-seed 1` to postpone acting on
each mix-change notification by an independently sampled 0–100 ms per receiver.
The same seed repeats the draws. The range is a scenario assumption. Random
samples exercise variability; a worst-case test must explicitly choose the
delay bound. This option models notification delay only. Clock probes and HTTP
transit times retain their measured loopback timings.

For a paired comparison, run each case in a fresh isolated stack with identical
arguments and change only `--join-spacing-ms`. Read startup rate-limit counts,
how many receivers are connected, and how many fetch the revision within two
seconds. A queue changes the startup burst; steady polling still consumes the
room quota.

In an isolated one-room comparison, 40 receivers attempted to join together
with four tracks, a 16-second warm-up, a six-second measurement window and
0–100 ms of added notification delay (seed 1). Both runs ended with 40 sockets
connected. With immediate admission, 40 receivers fetched the new revision
within two seconds. With 250 ms between startup slots, the final slot was
9.748 seconds out and all 40 post-change state requests received HTTP 429.
The synthetic clients continued connecting even after a manifest HTTP error.
This single pair of runs measures this pacing policy on the local stack.

A local 300-receiver run used 90 seconds of warm-up and 60 seconds of
measurement with the same four-track room, seed and jitter. Simultaneous
startup exhausted the 640 MiB web limit in 25 seconds, before publication.
With 250 ms startup slots, all 300 WebSockets were connected at publication
and remained connected at the end. The last slot waited 74.7 seconds. Of 300
receivers, 152 fetched the new revision before the window ended and zero
fetched it within two seconds. During startup 61 manifest requests succeeded
and 239 were throttled. Simulated clients continue after manifest errors.
The first queued attempt exhausted the generator's Redis connection pool and
was discarded. The completed run used eight pooled connections, with other
arrivals waiting to reserve their slots.

## Direct mix delivery with cached sound

Add `--push-mix` to advertise the new receiver capability. Omit it for the
legacy HTTP comparison against the same server. Supply `--cached-player-python`
with a Python interpreter from the player environment to measure preparation.
For example, use the following arguments in a fresh isolated stack for each run.

```sh
make sync-stress BENCH_ARGS="--case 300,4,1,live --spread 0 --warmup 90 --seconds 60 --join-spacing-ms 250 --notification-jitter-ms 100 --latency-seed 1 --cached-player-python $PWD/src/player/.venv/bin/python --push-mix"
```

Each simulated receiver has its own native player and clock estimate. A headless
process loads cached synthetic WAVs and runs the production mix scheduler. The
clock consumes timestamps from each receiver's real WebSocket probes. Readiness
requires installation of the published revision with all required target sounds
and an initialized clock before the server's actual `effective_at` timestamp.
The probe runs outside the server resource quota and uses a null audio device.
It measures software readiness under a warm-cache assumption. The
`before_effective_at_with_manifest` count also requires a successful initial
manifest fetch. Public Wi-Fi, DAC output and audible alignment require separate
measurements. Periodic HTTP reconciliation and startup state requests are active
in both benchmark modes.

With all 300 sockets connected before the change, the local comparison gave
the following counts. The two push runs used the same client-facing message.
The repeat used the final, backwards-compatible internal Redis event name.

| Receivers out of 300 | HTTP after notification | Direct push | Direct push repeat |
| --- | ---: | ---: | ---: |
| Received the new mix by the end of observation | 155 | 300 | 300 |
| Installed it and had a ready clock by the end | 114 | 252 | 249 |
| Ready before the scheduled transition | 0 | 38 | 47 |
| Ready on time and also fetched the initial manifest | 0 | 6 | 5 |

Both push runs reached 95% of receivers in about 3.5–3.6 seconds. Only 62
initial manifest requests succeeded in each push run, so the warm-cache
readiness counts should be interpreted separately from fresh player startup.

### Receiver rate-limit decision (2026-12-07)

Keep the current limits for now. Receivers sharing a room player also share
its default allowance of 120 HTTP reads per minute across the sound manifest,
current mix, and player state endpoints. Receiving a pushed mix uses none of
that allowance. Voting has its own default of one vote per listener per minute.

Revisit the receiver allowance if larger rooms become a deployment target.
At a 30-second polling interval, 300 receivers make about 600 fallback reads
per minute in one room, before startup traffic. Measure successful manifest
reads and server load under that workload before choosing a new limit.
