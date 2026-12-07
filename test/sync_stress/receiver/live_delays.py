"""Exercise the real clock and WebSocket client with loopback message delays."""
import argparse
import asyncio
from collections import defaultdict
import json
import math
import os
import time

from websockets.asyncio.server import serve
from app.live import watch_player_changes
from app.sync import ServerClock

from clock_trace import PHASES, delays


async def sleep_until(when):
    await asyncio.sleep(max(0, when-time.monotonic()))


async def run(seconds):
    cases = [*PHASES, "changing_independently", "changing_symmetric_control"]
    clocks = {case: [ServerClock() for _ in range(4)] for case in cases}
    online_ms = defaultdict(list)
    first_ready_ms = defaultdict(dict)
    rtts = defaultdict(list)
    error_ms = defaultdict(list)
    clients = []
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    launch = time.monotonic()

    async def accept(ws):
        key = ws.request.headers["X-API-Key"]
        case,i = key.split(":")
        i = int(i)
        assert key in {f"{names}:{j}" for names in cases for j in range(4)}
        await ws.send(json.dumps({"type":"player.ready","schema_version":1,"sync_version":1}))
        last_in = last_out = 0
        pending = set()

        async def echo(probe, incoming, back, send_after):
            await sleep_until(incoming)
            t1=time.time()
            await asyncio.sleep(.002)
            t2=time.time()
            await sleep_until(send_after)
            await ws.send(json.dumps({**probe,"type":"player.time_pong","server_receive":t1,"server_send":t2}))

        try:
            async for raw in ws:
                p=json.loads(raw)
                assert p["type"]=="player.time_ping"
                forward,back = delays(case,i,p["id"])
                source=time.monotonic()
                last_in=max(source+forward,last_in+.0001)
                last_out=max(last_in+.002+back,last_out+.0001)
                rtts[case].append((forward+back)*1000)
                task=asyncio.create_task(echo(p,last_in,back,last_out))
                pending.add(task)
                task.add_done_callback(pending.discard)
        finally:
            tasks = list(pending)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)

    async with serve(accept,"127.0.0.1",0) as fixture:
        endpoint=f"ws://127.0.0.1:{fixture.sockets[0].getsockname()[1]}/ws/player/"
        for case in cases:
            for i,clock in enumerate(clocks[case]):
                clients.append(asyncio.create_task(watch_player_changes(f"{case}:{i}", lambda: None,
                    lambda status: None, url=endpoint, clock=clock)))
        try:
            while time.monotonic()-launch < seconds:
                local, epoch = time.monotonic(), time.time()
                for case, group in clocks.items():
                    values = [c.server_time(local) for c in group]
                    for i,v in enumerate(values):
                        if v is not None:
                            first_ready_ms[case].setdefault(i,(local-launch)*1000)
                    if all(v is not None for v in values):
                        online_ms[case].append((max(values)-min(values))*1000)
                        error_ms[case].append(max(abs(v-epoch) for v in values)*1000)
                await asyncio.sleep(.01)
        finally:
            for task in clients:
                task.cancel()
            await asyncio.gather(*clients,return_exceptions=True)
    output = {}
    for case in cases:
        skew=sorted(online_ms[case])
        assert skew and len(first_ready_ms[case]) == 4, f"{case}: not all clock estimates became ready"
        output[case]={
            "injected_rtt_ms_range":[round(min(rtts[case]),3),round(max(rtts[case]),3)],
            "latest_clock_ready_ms": round(max(first_ready_ms[case].values()),3),
            "clock_skew_p95_ms": round(skew[math.ceil(len(skew)*.95)-1],3),
            "clock_skew_max_ms": round(max(skew),3),
            "absolute_clock_error_max_ms": round(max(error_ms[case]),3),
        }
    print(json.dumps(output,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds",type=int,default=32)
    args=parser.parse_args()
    if not 5 <= args.seconds <= 120:
        parser.error("choose 5–120 seconds")
    asyncio.run(run(args.seconds))
