"""Exercise a cached-audio receiver's network startup using the native client and socket."""
import asyncio
import random
import time
from functools import partial
from urllib.error import HTTPError

from app import client, live
from app.sync import ServerClock


async def run_receiver(token, barrier, events, seed, *, ws_url=None):
    """Release every manifest fetch together; each response unblocks only its own receiver."""
    def record(kind, **values):
        events.append({"kind": kind, "at": time.time(), **values})

    def fetch(request, name):
        if name == "manifest":
            barrier.wait(timeout=30)
        record(name + "_start")
        try:
            response = request(token)
        except (OSError, ValueError) as exc:
            record(name, status=exc.code if isinstance(exc, HTTPError) else type(exc).__name__)
            return None
        record(name, status=200, revision=response.get("playback_sync", {}).get("revision"))
        return response

    manifest = await asyncio.to_thread(fetch, partial(client.get_latest_manifest, startup=True), "manifest")
    if manifest is None:
        return
    clock = ServerClock()
    refresh = asyncio.Event()
    refresh.set()
    interval = 30
    delay = random.Random(seed).uniform(interval / 2, interval * 1.5)

    async def states():
        while True:
            await refresh.wait()
            refresh.clear()
            await asyncio.to_thread(fetch, client.get_player_info, "state")

    async def polls():
        await asyncio.sleep(delay)
        while True:
            refresh.set()
            await asyncio.sleep(interval)

    def mix(payload):
        record("mix", revision=payload["playback_sync"]["revision"], clock_ready=clock.ready)

    def status(value):
        record("socket", status=value)

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(states())
        tasks.create_task(polls())
        tasks.create_task(live.watch_player_changes(token, refresh.set, status, clock=clock,
                                                   on_mix=mix, url=ws_url))


async def run_fixture(config):
    import json
    import sys
    import threading
    from concurrent.futures import ThreadPoolExecutor

    tokens = config["tokens"]
    count = config["receivers"]
    client.API_BASE_URL = f"http://127.0.0.1:{config['port']}/api"
    ws_url = f"ws://127.0.0.1:{config['port']}/ws/player/"
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=count + 1))
    released = loop.create_future()

    def release():
        loop.call_soon_threadsafe(released.set_result, time.time())

    barrier = threading.Barrier(count, action=release)
    events = [[] for _ in range(count)]
    tasks = [asyncio.create_task(run_receiver(tokens[i % len(tokens)], barrier, events[i],
                                              f"poll:1:{i}", ws_url=ws_url))
             for i in range(count)]
    try:
        start = await asyncio.wait_for(released, timeout=35)
        print(json.dumps({"start": start}), flush=True)
        await asyncio.to_thread(sys.stdin.readline)
        for task in tasks:
            if task.done():
                task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    print(json.dumps(events), flush=True)


if __name__ == "__main__":
    import json
    import sys

    asyncio.run(run_fixture(json.loads(sys.stdin.readline())))
