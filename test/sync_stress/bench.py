"""Drive real loopback CoSound APIs, without downloading or rendering media."""
import argparse
import asyncio
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from statistics import mean
import json
import math
import os
from pathlib import Path
import random
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

import django
from django.conf import settings
from redis.asyncio import BlockingConnectionPool, Redis
from websockets.asyncio.client import connect

now = time.monotonic


def pct(values, fraction=0.95):
    return round(sorted(values)[math.ceil(len(values)*fraction)-1], 3) if values else None


class Metrics:
    def __init__(self, cgroups):
        self.live = False
        self.status = defaultdict(Counter)
        self.latency = defaultdict(list)
        self.sizes = defaultdict(list)
        self.resources = defaultdict(list)
        self.cgroups = dict(zip(("web", "db", "redis"), (Path("/sys/fs/cgroup") / p.lstrip("/") for p in cgroups)))
        self.pushes = []
        self.join_waits = []
        self.playback_probe = None
        self.manifest_ok = set()
        self.direct_receipts = defaultdict(dict)
        self.connected = set()
        self.revisions = defaultdict(dict)

    def probe(self, receiver, kind, **fields):
        if self.playback_probe is not None:
            packet = {"receiver": receiver, "kind": kind, **fields}
            self.playback_probe.stdin.write((json.dumps(packet) + "\n").encode())

    def event(self, category, status, started, size=0):
        if self.live:
            self.status[category][str(status)] += 1
            if status in (200, "ok"):
                self.latency[category].append((now() - started)*1000)
                if size:
                    self.sizes[category].append(size)

    def sample(self):
        for name, path in self.cgroups.items():
            cpu = dict(s.split() for s in (path/"cpu.stat").read_text().splitlines())
            self.resources[name].append((now(), int(cpu["usage_usec"]), int((path/"memory.current").read_text()),
                                         int(cpu.get("nr_throttled", 0))))

    def report(self):
        units = {}
        for name, points in self.resources.items():
            a, b = points[0], points[-1]
            intervals = [(y[1]-x[1])/(y[0]-x[0])/10000 for x, y in zip(points, points[1:])]
            units[name] = {
                "avg_cpu_pct_one_core": round((b[1]-a[1])/(b[0]-a[0])/10000, 2),
                "p95_cpu_pct_one_core": pct(intervals),
                "peak_sampled_mib": round(max(p[2] for p in points)/2**20, 2),
                "cpu_throttled_periods": b[3]-a[3],
            }
        return {"counts": dict(self.status), "p95_ms": {k:pct(v) for k,v in self.latency.items()},
                "mean_response_bytes": {k:round(mean(v)) for k,v in self.sizes.items()},
                "resources": units, "updates": self.pushes,
                "connected_at_end": len(self.connected)}


def http(port, token, endpoint, body=None):
    headers = {"X-API-Key": token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = Request(f"http://127.0.0.1:{port}/api/{endpoint}", data=data, headers=headers)
    try:
        with urlopen(req, timeout=6) as res:
            raw = res.read()
            return res.status, raw
    except HTTPError as exc:
        exc.close()
        return exc.code, b""
    except (OSError, TimeoutError):
        return "transport_error", b""


class ManifestQueue:
    """One FIFO worker handles all rooms' initial HTTP requests in this generator."""

    def __init__(self):
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.attempts = []

    def _fetch(self, receiver_id, room_id, port, token):
        started = now()
        status, body = http(port, token, "manifest")
        self.attempts.append({
            "receiver": receiver_id, "room": room_id, "status": status,
            "started": started, "finished": now(),
        })
        return status, body, started

    async def fetch(self, receiver_id, room_id, port, token):
        return await asyncio.get_running_loop().run_in_executor(
            self.worker, self._fetch, receiver_id, room_id, port, token
        )

    def close(self):
        self.worker.shutdown(wait=True, cancel_futures=True)


# One atomic reservation per arriving receiver. Redis time keeps concurrent
# reservations in order even when the harness uses more than one client.
RESERVE_JOIN = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
local slot = math.max(now, tonumber(redis.call('GET', KEYS[1]) or 0))
local next_slot = slot + tonumber(ARGV[1])
redis.call('SET', KEYS[1], next_slot, 'PX', next_slot - now + 1000)
return slot - now
"""


async def receiver(args, room, i, metrics, initial_delay, has_spatial, mode, queue, case_id, manifest_queue=None):
    await asyncio.sleep(initial_delay)
    pk, token = room
    if args.join_spacing_ms:
        wait_ms = await queue.eval(RESERVE_JOIN, 1, f"sync-bench:{case_id}:{pk}", args.join_spacing_ms)
        await asyncio.sleep(wait_ms / 1000)
        metrics.join_waits.append(wait_ms)
    jitter = random.Random(f"{args.latency_seed}:{i}")
    refresh = asyncio.Event()
    presence = {"instance_id": str(UUID(int=i+1)), "name": f"Receiver {i+1}", "channels": [0, 1]}

    async def request(category, endpoint, payload=None):
        start = now()
        status, data = await asyncio.to_thread(http, args.port, token, endpoint, payload)
        metrics.event(category, status, start, len(data))
        return status, data

    async def states():
        while True:
            await refresh.wait()
            refresh.clear()
            status, data = await request("state", "player")
            if status == 200:
                info = json.loads(data)
                metrics.probe(i, "http", info=info)
                rev = info["playback_sync"]["revision"]
                metrics.revisions[rev].setdefault(i, time.time())

    async def poll():
        interval = 5 if mode == "poll5" else 30
        delay = interval
        if not getattr(args, "fixed_poll_phase", False):
            phase = random.Random(f"poll:{args.latency_seed}:{i}")
            delay = phase.uniform(max(5, interval / 2), interval * 1.5)
        while True:
            await asyncio.sleep(delay)
            refresh.set()
            delay = interval

    async def announce():
        if not has_spatial:
            return
        while True:
            await request("presence", "spatial/presence", presence)
            await asyncio.sleep(25)

    def accept_push(mix):
        rev = mix["playback_sync"]["revision"]
        metrics.direct_receipts[rev].setdefault(i, time.time())
        metrics.revisions[rev].setdefault(i, time.time())
        metrics.probe(i, "push", info=mix)

    async def socket_loop():
        if mode in ("poll5", "poll30"):
            return
        headers = {"X-API-Key": token}
        if args.push_mix:
            headers["X-CoSound-Mix-Version"] = "1"
        while True:
            try:
                started = now()
                async with connect(f"ws://127.0.0.1:{args.port}/ws/player/",
                                   additional_headers=headers,
                                   ping_interval=20, open_timeout=10, close_timeout=1) as ws:
                    ready = json.loads(await asyncio.wait_for(ws.recv(), 10))
                    if ready["type"] != "player.ready":
                        raise RuntimeError("player.ready missing")
                    metrics.event("socket_ready", "ok", started)
                    metrics.connected.add(i)
                    refresh.set()
                    metrics.probe(i, "reset")
                    seq = 0
                    good = 0
                    next_ping = now()
                    pending = {}
                    while True:
                        if now() >= next_ping:
                            sent = now()
                            pending = {k:t for k,t in pending.items() if sent-t < 5}
                            seq += 1
                            pending[seq] = sent
                            await ws.send(json.dumps({"type":"player.time_ping", "schema_version":1,
                                                      "id":seq, "client_send":sent}))
                            next_ping = sent + (0.15 if seq < 8 else 2)
                        try:
                            packet = json.loads(await asyncio.wait_for(ws.recv(), max(0, next_ping-now())))
                        except TimeoutError:
                            continue
                        if packet["type"] == "player.time_pong" and packet["id"] in pending:
                            sent = pending.pop(packet["id"])
                            metrics.event("clock_rtt", "ok", sent, len(json.dumps(packet)))
                            metrics.event("clock_server_processing", "ok",
                                          now()-(packet["server_send"]-packet["server_receive"]))
                            received = now()
                            if received - sent <= 5:
                                metrics.probe(i, "clock", sample=[sent, packet["server_receive"],
                                                                  packet["server_send"], received])
                            good += 1
                            if good == 3:
                                refresh.set()
                        elif packet["type"] == "player.changed":
                            mix = packet.get("mix") if args.push_mix else None
                            delay = jitter.uniform(0, args.notification_jitter_ms) / 1000
                            if mix is None:
                                asyncio.get_running_loop().call_later(delay, refresh.set)
                            else:
                                asyncio.get_running_loop().call_later(delay, accept_push, mix)
            except Exception as error:
                if type(error).__name__ not in {"ConnectionClosedOK"}:
                    metrics.event("socket", type(error).__name__, started)
                metrics.connected.discard(i)
                await asyncio.sleep(1)

    # Startup manifest and initial state; periodic fetches use the cached manifest.
    if manifest_queue is None:
        manifest_status, _ = await request("manifest", "manifest")
    else:
        manifest_status, body, started = await manifest_queue.fetch(i, pk, args.port, token)
        metrics.event("manifest", manifest_status, started, len(body))
        if manifest_status != 200:
            return  # The player exits setup if its initial manifest request fails.
    if manifest_status == 200:
        metrics.manifest_ok.add(i)
    refresh.set()
    tasks = [asyncio.create_task(f()) for f in (states, poll, announce, socket_loop)]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        metrics.connected.discard(i)


async def stages(args):
    from fixtures import seed, configure, change_mix, HAS_SPATIAL
    # players, tracks, rooms, scenario, measured seconds. Model the real 30 s / 25 s cadence.
    sweep = [(0,4,1,"live"), *[(n,4,1,"live") for n in (1,2,3,4,5,6,7,10,20,40,60,80,100)],
             *[(n,t,r,"live") for n in (2,3,4) for r in (1,2) for t in (8,16)],
             (40,8,2,"live"), (100,4,2,"live"), (100,4,4,"live"), (100,16,1,"live"), (100,16,4,"live"),
             (20,4,1,"poll5"), (60,4,1,"poll5"), (100,4,1,"poll5"), (100,4,4,"poll5")]
    if args.quick:
        sweep = [(0,4,1,"live"), (2,4,1,"live"), (4,8,2,"live"), (20,4,1,"poll5")]
    if args.case:
        sweep = [(int(n), int(t), int(r), mode) for n,t,r,mode in (c.split(",") for c in args.case)]
    rooms, sounds = await asyncio.to_thread(seed, max(case[2] for case in sweep))
    rng = random.Random(20261207)
    for n, tracks, room_count, mode in sweep:
        selected = rooms[:room_count]
        await asyncio.to_thread(configure, selected, sounds, tracks, HAS_SPATIAL)
        # Pre-register the already deployed outputs. Cold registration is measured separately.
        for i in range(n):
            if HAS_SPATIAL:
                _, token = selected[i % room_count]
                status, _ = await asyncio.to_thread(http, args.port, token, "spatial/presence",
                                    {"instance_id": str(UUID(int=i+1)), "name": f"Receiver {i+1}",
                                     "channels": [0,1]})
                if status != 200:
                    raise RuntimeError(f"fixture presence failed: HTTP {status}")
        from fixtures import cache
        await asyncio.to_thread(cache.clear)
        data = Metrics(args.cgroups)
        startup = Metrics(args.cgroups)
        # Record startup separately by sharing the counters until the steady window.
        data.live = True
        spread = args.spread if args.spread is not None else min(10, args.warmup/2)
        offsets = [rng.uniform(0, spread) for _ in range(n)]
        queue = None
        if args.join_spacing_ms:
            pool = BlockingConnectionPool.from_url(settings.REDIS_URL, max_connections=8, timeout=10)
            queue = Redis.from_pool(pool)
        if args.cached_player_python:
            root = Path(__file__).resolve().parents[2]
            probe = await asyncio.create_subprocess_exec(
                args.cached_player_python, str(root / "test/sync_stress/receiver/cached_mix.py"),
                env={**os.environ, "PYTHONPATH": str(root / "src/player/src")},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            )
            probe.stdin.write((json.dumps({"count": n, "sounds": sounds[:tracks]}) + "\n").encode())
            if (await probe.stdout.readline()).strip() != b"ready":
                await probe.wait()
                raise RuntimeError("The native playback probe failed to initialize")
            data.playback_probe = probe
        manifest_queue = ManifestQueue() if args.serial_startup else None
        case_id = uuid4().hex
        tasks = [asyncio.create_task(receiver(args, selected[i % room_count], i, data, offsets[i],
                                              HAS_SPATIAL, mode, queue, case_id, manifest_queue))
                 for i in range(n)]
        try:
            await asyncio.sleep(args.warmup)
            startup.status, startup.latency = data.status, data.latency
            data.status, data.latency, data.sizes = defaultdict(Counter), defaultdict(list), defaultdict(list)
            if args.join_spacing_ms or args.notification_jitter_ms:
                (Path(args.out) / "startup.json").write_text(json.dumps({
                    "connected_after_warmup": len(data.connected), "startup_counts": dict(startup.status),
                    "receivers_with_slots": len(data.join_waits) if queue is not None else None,
                }) + "\n")
            duration = (args.seconds or (70 if n==100 else 34)) if not args.quick else 8
            print(f"Measuring {n} receivers / {tracks} tracks / {room_count} room(s) / {mode} ({duration}s)", flush=True)
            deadline = now()+duration
            next_change = now()+duration*0.45
            connected_before_change = 0
            changed = n == 0
            revisions = {}
            published = 0
            data.sample()
            while now() < deadline:
                if not changed and now() >= next_change:
                    connected_before_change = len(data.connected)
                    # Publish a real timeline change; no prediction or voting computation.
                    published, revisions = await asyncio.to_thread(change_mix, selected, 0.5)
                    changed = True
                await asyncio.sleep(min(1, max(0, deadline-now())))
                data.sample()
            for task in tasks:
                if task.done() and not task.cancelled():
                    task.result()
            seen = [(stamp-published)*1000 for rev in revisions.values()
                    for stamp in data.revisions[rev].values()]
            data.pushes.append({"received":len(seen), "expected":n, "p95_refresh_ms":pct(seen),
                                "before_2s_lead":sum(0 <= v < 2000 for v in seen)})
            row = {"receivers":n, "tracks":tracks, "rooms":room_count, "mode":mode,
                   "spatial_payload":HAS_SPATIAL, "duration_s":duration,
                   "startup_counts":dict(startup.status), **data.report()}
            if data.playback_probe is not None:
                observed_until = time.time()
                data.playback_probe = None
                output, _ = await probe.communicate()
                if probe.returncode:
                    raise RuntimeError("Native playback probe failed")
                receipts = json.loads(output)
                prepared = [(int(i), stamp, effective, source)
                            for rev in revisions.values()
                            for i, (stamp, effective, source) in receipts.get(rev, {}).items()
                            if published <= stamp <= observed_until]
                on_time = [i for i, stamp, effective, _ in prepared if stamp < effective]
                row["cached_playback"] = {
                    "direct_push": args.push_mix,
                    "push_received": sum(len(data.direct_receipts[rev]) for rev in revisions.values()),
                    "manifest_ok": len(data.manifest_ok), "clock_ready_and_installed": len(prepared),
                    "before_effective_at": len(on_time),
                    "before_effective_at_with_manifest": len(set(on_time) & data.manifest_ok),
                    "first_install_source": dict(Counter(source for _, _, _, source in prepared)),
                }
            if args.join_spacing_ms or args.notification_jitter_ms:
                row["experiment"] = {
                    "join_spacing_ms": args.join_spacing_ms,
                    "connected_before_change": connected_before_change,
                    "admitted": len(data.join_waits) if queue is not None else None,
                    "max_assigned_wait_ms": max(data.join_waits, default=0),
                    "notification_jitter_ms": args.notification_jitter_ms,
                    "latency_seed": args.latency_seed,
                }
            if manifest_queue is not None:
                attempts = list(manifest_queue.attempts)
                row["serial_startup"] = {
                    "attempts": attempts,
                    "manifest_success_by_room": {
                        str(pk): sum(a["room"] == pk and a["status"] == 200 for a in attempts)
                        for pk, _ in selected
                    },
                }
            with (Path(args.out)/"results.jsonl").open("a") as file:
                file.write(json.dumps(row)+"\n")
            print(json.dumps(row), flush=True)
        except FileNotFoundError as error:
            failure = {"startup_counts": dict(startup.status), "admissions_completed": len(data.join_waits),
                       "receivers": n, "tracks": tracks, "rooms": room_count, "mode": mode,
                       "started_seconds": args.warmup, "error": str(error),
                       "measured_counts": dict(data.status)}
            with (Path(args.out)/"failure.json").open("w") as file:
                json.dump(failure,file,indent=2)
            raise RuntimeError("A measured service exited; see failure.json and service logs") from error
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if args.cached_player_python and probe.returncode is None:
                probe.kill()
                await probe.wait()
            if manifest_queue is not None:
                manifest_queue.close()
            if queue is not None:
                await queue.aclose()
        await asyncio.sleep(1)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cgroups", nargs=3, required=True)
    p.add_argument("--initial-http-only", action="store_true",
                   help="Measure one manifest request per receiver, with no timeout, retry or later traffic")
    p.add_argument("--quick", action="store_true")
    p.add_argument("--fixed-poll-phase", action="store_true", help="Compare with the old fixed first fallback interval")
    p.add_argument("--case", action="append", help="receivers,tracks,rooms,live|poll5|poll30, repeatable")
    p.add_argument("--seconds", type=int)
    p.add_argument("--warmup", type=int, default=14)
    p.add_argument("--spread", type=float, help="stagger receiver starts across this many seconds")
    admission = p.add_mutually_exclusive_group()
    admission.add_argument("--serial-startup", action="store_true",
                           help="Run one initial manifest request at a time across all rooms")
    admission.add_argument("--join-spacing-ms", type=int, default=0, help="Minimum spacing of reserved startup slots per room")
    p.add_argument("--notification-jitter-ms", type=int, default=0, help="Maximum added delay before acting on a notification")
    p.add_argument("--latency-seed", type=int, default=1)
    p.add_argument("--push-mix", action="store_true", help="Accept mix state on the WebSocket")
    p.add_argument("--simultaneous-player-python", help="Run the native receiver network startup from one shared barrier")
    p.add_argument("--cached-player-python", help="Player interpreter for native cached plan readiness measurements")
    args = p.parse_args()
    if min(args.join_spacing_ms, args.notification_jitter_ms) < 0:
        p.error("Timing options must be nonnegative")
    if not 1 <= args.port <= 65535 or not 2 <= args.warmup <= 120 or args.seconds is not None and not 4 <= args.seconds <= 300:
        p.error("port, warmup or measurement duration outside allowed bound")
    if args.spread is not None and not 0 <= args.spread < args.warmup:
        p.error("spread must be >= 0 and shorter than warmup")
    for case in args.case or []:
        try:
            n,t,r,mode = case.split(",")
            assert 0 <= int(n) <= 300 and 1 <= int(t) <= 32 and 1 <= int(r) <= max(4, int(n)) and mode in ("live","poll5","poll30")
        except (ValueError, AssertionError):
            p.error(f"invalid --case: {case}")
    from urllib.parse import urlsplit
    import os
    database = settings.DATABASES["default"]
    assert database["HOST"] == "127.0.0.1" and database["NAME"] == database["USER"] == "sync_bench"
    assert settings.ALLOWED_HOSTS == ["127.0.0.1"] and urlsplit(os.environ["REDIS_URL"]).hostname == "127.0.0.1"
    django.setup()
    if args.simultaneous_player_python:
        if (not args.case or len(args.case) != 1 or args.initial_http_only or args.quick
                or args.join_spacing_ms or args.serial_startup or args.spread):
            p.error("Simultaneous startup requires one live case without paced admission")
        count, tracks, rooms, mode = args.case[0].split(",")
        if mode != "live" or int(count) < 1:
            p.error("Simultaneous startup needs at least one live receiver")
        from simultaneous_case import run
        run(args, int(count), int(tracks), int(rooms))
    elif args.initial_http_only:
        if not args.case or len(args.case) != 1 or args.join_spacing_ms or args.quick:
            p.error("--initial-http-only requires a single --case without timed admission or --quick")
        receiver_count, _, room_count, _ = args.case[0].split(",")
        if not int(receiver_count):
            p.error("--initial-http-only needs at least one receiver")
        from initial_requests import run
        run(args, int(receiver_count), int(room_count))
    else:
        asyncio.run(stages(args))
