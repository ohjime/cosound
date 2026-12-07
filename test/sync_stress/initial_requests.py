"""Measure one initial manifest request per simulated receiver."""
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from threading import Barrier
from time import monotonic_ns


def fetch(port, token, expected_ids, start_gate=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=None)
    status = None
    error = ""
    if start_gate is not None:
        start_gate.wait()
    sent_at = datetime.now(timezone.utc).isoformat()
    started = monotonic_ns()
    try:
        connection.request("GET", "/api/manifest", headers={"X-API-Key": token})
        response = connection.getresponse()
        status = response.status
        body = response.read()
        finished = monotonic_ns()
        if status != 200:
            error = f"HTTP {status}"
        elif set(json.loads(body)) != expected_ids:
            error = "Unexpected sound list"
    except (OSError, HTTPException, ValueError, TypeError) as exc:
        finished = monotonic_ns()
        error = f"{type(exc).__name__}: {exc}"
    finally:
        connection.close()
    return sent_at, (finished - started) / 1e6, status, error


def run(args, receiver_count, room_count):
    from fixtures import seed
    rooms, sound_ids = seed(room_count)
    expected = {str(pk) for pk in sound_ids}
    # Each receiver makes a single request. Queue wait is outside the measured interval.
    workers = 1 if args.serial_startup else receiver_count
    start_gate = None if args.serial_startup else Barrier(receiver_count)
    directory = Path(args.out)
    with (directory / "initial-requests.csv").open("x", newline="") as report:
        writer = csv.writer(report)
        writer.writerow(["player", "receiver", "request_started_utc", "elapsed_ms", "http_status", "error"])
        report.flush()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = {}
            for i in range(receiver_count):
                player = i % room_count
                job = pool.submit(fetch, args.port, rooms[player][1], expected, start_gate)
                pending[job] = (player + 1, i // room_count + 1)
            for job in as_completed(pending):
                writer.writerow([*pending[job], *job.result()])
                report.flush()
