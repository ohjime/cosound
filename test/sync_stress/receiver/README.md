# Native receiver recovery and simulated network timing

These fixtures run the native CoSound player with cached synthetic audio. They
bind a stub HTTP/WS server to ephemeral IPv4 loopback ports, bypass proxies,
use a synthetic key, and replace the physical output with a null stream. They
do not use the venue, deployment, real audio hardware, or credentials.

- `receiver_recovery.py 0`: native default 30-second fallback while WebSocket
  is offline; publish just after a poll to exercise the slowest polling phase.
- `receiver_recovery.py 5`: real runtime setting for 5-second fallback. Also
  tests a healthy notification, HTTP 503 then recovery, a 6-second stale request
  with 36 pending notifications, and a stalled request crossing the native
  15-second timeout. The real audio callback is sampled in-process.
- `ready_only.py`: forced reconnect; verify reapplication before the 30-second
  poll, without an explicit change notification.
- `clock_trace.py`: deterministic time trace using four instances of
  CoSound's `ServerClock`; no sockets or wall-clock waits. Tests minimal,
  mixed steady, uniformly high, and independently changing delays, plus a
  symmetric-delay control. Oscillator drift is −100, −35, +40 and +100 ppm;
  simulated server processing is 2 ms, with a 10-second outage and holdover.

## Run

From the repository root, with Python 3.13+, `uv`, and the player's shared
audio libraries installed (e.g. PortAudio; no sound device required):

```bash
export PYTHONPATH="$PWD/src/player/src"
export PYTHONDONTWRITEBYTECODE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
receiver=test/sync_stress/receiver

uv run --project src/player --locked python "$receiver/clock_trace.py"
uv run --project src/player --locked python "$receiver/ready_only.py"
uv run --project src/player --locked python "$receiver/receiver_recovery.py" 5
uv run --project src/player --locked python "$receiver/receiver_recovery.py" 0
```

Alternatively, replace `uv run --project src/player --locked python` with the
interpreter from an already provisioned player environment. The receiver
scripts generate and remove their own WAV under the system temporary
directory. Results are JSON on stdout. The 5-second suite may take about
a minute, depending on reconnect backoff; the default suite takes about 60 s.

## Interpretation

The replay measures elapsed time until the new state is applied to the native
player. It does not measure when a physical fade finishes, acoustic skew,
wireless speaker delay, or continuous output against a real DAC. The callback
samples only show whether the fixture continued to render nonzero cached
audio. This isn't a global worst-case bound: uncached downloads and
conditioning, repeated errors, and production API throttling can add delay.
The stub does not implement rate limits or measure server bandwidth/capacity.

The clock trace reports clock estimate errors and inter-receiver clock skew,
not audio latency. Clock reacquisition starts at protocol-ready, so it
does not include reconnect backoff or state-fetch time. A receiver can have
a good clock and still get the new mix too late to start a shared fade on time.

### Reference measurements (Domain, isolated d9b65df source)

| Replay case | State applied |
| --- | ---: |
| Healthy local WebSocket notification | 0.006 s |
| Offline WS, just after previous 5 s / 30 s poll | 5.001 / 29.997 s |
| 5 s poll with first request returning HTTP 503 | 9.995 s |
| Stale request + burst; latest state applied | 6.009 s |
| HTTP client timeout; latest state applied | 15.010 s |
| Forced local reconnect, no poll or notification | 0.782 s |

Each number was a single controlled observation, not a pass threshold.
Both fallback runs had nonzero audio in all sampled null callbacks.

| Four-receiver clock case | RTT (excl. server processing) | Slowest three fresh samples after ready | Max online pairwise skew | Max holdover skew |
| --- | --- | ---: | ---: | ---: |
| Minimal symmetric | 2 ms all | 304 ms | 1.398 ms | 2.588 ms |
| Mixed steady symmetric | 10/40/120/300 ms | 602 ms | 1.688 ms | 2.572 ms |
| Uniform high symmetric | 300 ms all | 602 ms | 1.764 ms | 2.358 ms |
| Independently changing, asymmetric | approx. 21–477 ms | 573 ms | 107.837 ms | 89.750 ms |
| Same changing RTT inputs, symmetric control | approx. 21–477 ms | 573 ms | 1.460 ms | 2.378 ms |

Under this model, directional asymmetry explains much more clock error than
RTT magnitude alone. These are simulated results, not a measurement of Bose,
Kipnes Wi-Fi or acoustic performance.

For a second check, run the native WebSocket client itself against a loopback
fixture that delays application messages in both directions:

```sh
PYTHONPATH="$PWD/src/player/src" uv run --project src/player python test/sync_stress/receiver/live_delays.py
```

This measures real software clock estimates over those modeled delay patterns;
it does not emulate radio airtime or measure speaker output.
