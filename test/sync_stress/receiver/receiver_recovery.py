"""CoSound native receiver on loopback, using real Textual, HTTP, WebSocket, playback and a null DAC."""
import argparse
import asyncio
import json
import os
import threading
import time
import wave
from contextlib import asynccontextmanager, contextmanager
from tempfile import TemporaryDirectory
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from websockets.asyncio.server import serve
import numpy as np
from app import client, tui
from app.devices import OutputDevice
from app.player import SoundDevicePlayer

def now(): return time.monotonic()

class NullStream:
    def __init__(self, **kwargs): pass
    def start(self): pass
    @property
    def time(self): return now()

class Fixture:
    def __init__(self, interval):
        self.interval=interval
        self.revision="initial"
        self.gain=.5
        self.issue_at=time.time()-3
        self.requests=[]
        self.ws_events=[]
        self.mode="healthy"
        self.http_action=None
        self.socket=None
        self.epoch=time.time()-30
        self.inflight=0
        self.max_inflight=0
        self.guard=threading.Lock()
    def set(self, revision, gain=.65):
        self.revision, self.gain, self.issue_at = revision,gain,time.time()
        return now()
    def snapshot(self):
        v={"name":"Lab only","program_id":1,"layers":[{"sound_id":1,"gain":self.gain,"title":"Synthetic"}],
           "playback_sync":{"version":1,"revision":self.revision,"epoch":self.epoch,
             "effective_at":self.issue_at,"fade_seconds":0.2,"previous_layers":[]}}
        if self.interval: v["runtime"]={"state_refresh_interval_seconds":self.interval}
        return v
    async def accept(self, socket):
        assert socket.request.headers["X-API-Key"]=="loopback-fixture"
        self.ws_events.append((now(),self.mode))
        if self.mode=="down":
            await socket.close(1011,"test outage")
            return
        self.socket=socket
        try:
            await socket.send('{"type":"player.ready","schema_version":1,"sync_version":1}')
            async for msg in socket:
                p=json.loads(msg)
                if p["type"]=="player.time_ping":
                    p.update(type="player.time_pong",server_receive=time.time(),server_send=time.time())
                    await socket.send(json.dumps(p))
        except Exception as e:
            if socket.close_code not in (1000,1001,1011): raise
        finally:
            if self.socket is socket: self.socket=None
    async def notify(self,count=1):
        for _ in range(count): await self.socket.send('{"type":"player.changed","schema_version":1}')
    async def drop(self):
        self.mode="down"
        await self.socket.close(1011,"test outage")
    def start_http(self):
        fixture=self
        class HTTP(BaseHTTPRequestHandler):
            def log_message(self,*a): pass
            def do_GET(self):
                assert self.path=="/api/player"
                assert self.headers["X-API-Key"]=="loopback-fixture"
                with fixture.guard:
                    fixture.inflight+=1
                    fixture.max_inflight=max(fixture.max_inflight,fixture.inflight)
                    snap=fixture.snapshot()
                    action,fixture.http_action = fixture.http_action,None
                    fixture.requests.append((now(),snap["playback_sync"]["revision"],action))
                try:
                    if action=="503":
                        self.send_error(503)
                        return
                    if action=="stall6": time.sleep(6)
                    if action=="timeout": time.sleep(16)
                    data=json.dumps(snap).encode()
                    self.send_response(200); self.send_header("Content-Length",str(len(data))); self.end_headers()
                    self.wfile.write(data)
                except (ConnectionResetError,BrokenPipeError):
                    pass
                finally:
                    with fixture.guard: fixture.inflight-=1
        server=ThreadingHTTPServer(("127.0.0.1",0),HTTP)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        return server

class RealApp(tui.CosoundPlayerApp):
    def __init__(self,*a,**kw):
        super().__init__(*a,**kw)
        self.applied=[]
        self.errors=[]
    def _apply_state(self,info,changed):
        super()._apply_state(info,changed)
        if changed:self.applied.append((now(),info["playback_sync"]["revision"]))
    def _show_refresh_error(self,e):
        self.errors.append((now(),type(e).__name__,str(e)))
        return super()._show_refresh_error(e)

async def wait_for(pred, timeout=10):
    async with asyncio.timeout(timeout):
        while not (v:=pred()): await asyncio.sleep(.01)
        return v

async def callbacks(player, stats):
    frames,dt=1024,1024/48000
    deadline=now()
    out=np.zeros((frames,2),np.float32)
    while True:
        t=now()
        player._audio_callback(out,frames,SimpleNamespace(currentTime=t,outputBufferDacTime=t+.1),None)
        stats.append((t,float(np.sqrt(np.mean(out*out))),now()-t))
        deadline+=dt
        if deadline<now():deadline=now()
        await asyncio.sleep(max(0,deadline-now()))

@contextmanager
def synthetic_wav():
    """Create a one-second mono PCM fixture without writing to the checkout."""
    with TemporaryDirectory(prefix="cosound-receiver-") as directory:
        path = Path(directory) / "test_source.wav"
        samples = (np.sin(2 * np.pi * 113 * np.arange(48000) / 48000) * 5000).astype("<i2")
        with wave.open(str(path), "wb") as output:
            output.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            output.writeframes(samples.tobytes())
        yield path


@asynccontextmanager
async def local_fixture(fixture):
    """Route both native clients to stub endpoints and bypass inherited proxies."""
    http = fixture.start_http()
    try:
        async with serve(fixture.accept, "127.0.0.1", 0) as websocket:
            port = websocket.sockets[0].getsockname()[1]
            overrides = {
                "COSOUND_WS_URL": f"ws://127.0.0.1:{port}/ws/player/",
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
            }
            with patch.dict(os.environ, overrides), patch.object(
                client, "API_BASE_URL", f"http://127.0.0.1:{http.server_port}/api"
            ):
                yield
    finally:
        await asyncio.to_thread(http.shutdown)
        http.server_close()


def null_player():
    with patch("app.player.detect_output", return_value=OutputDevice(None, "Null DAC", 2, 48000, "Test")), patch(
        "app.player.sd.OutputStream", NullStream
    ):
        return SoundDevicePlayer(reverb_amount=0)


async def scenario(interval, wav):
    f = Fixture(interval)
    measures = {}
    async with local_fixture(f):
        player = null_player()
        app=RealApp("loopback-fixture",{"1":str(wav)},player)
        stats=[]
        async with app.run_test(size=(115,35)):
            task=asyncio.create_task(callbacks(player,stats))
            try:
                await wait_for(lambda: player.clock.ready and app.applied and not app._refresh_worker_running)
                await asyncio.sleep(.6)
                assert stats[-1][1]>0.001
                def got(rev): return next((t for t,n in app.applied if n==rev),None)
                async def measure(rev,t,timeout=12):
                    result=await wait_for(lambda:got(rev),timeout)
                    measures[rev]=round(result-t,3)
                if interval==5:
                    t=f.set("healthy");await f.notify();await measure("healthy",t)
                await f.drop()
                # Observe the next successful poll while WS stays unavailable;
                # then publish immediately after it for the near-worst phase.
                c=len(f.requests)
                await wait_for(lambda:len(f.requests)>c and not app._refresh_worker_running,35)
                t=f.set(f"fallback{interval or 30}")
                rms_start=now()
                await measure(f"fallback{interval or 30}",t,35)
                rms_end=now()
                sample_stats=[(a,b,c) for a,b,c in stats if rms_start<=a<=rms_end]
                measures["fallback_null_callback_nonzero_pct"]=round(100*sum(b>1e-3 for a,b,c in sample_stats)/len(sample_stats),3)
                measures["fallback_null_callback_max_gap_ms"]=round(1000*max(y[0]-x[0] for x,y in zip(sample_stats,sample_stats[1:])),2)
                if interval==5:
                    # A 503 should preserve prior audio and allow next tick to apply.
                    f.http_action="503";t=f.set("fallback_after503")
                    await measure("fallback_after503",t,13)
                    assert any(e[1]=="HTTPError" for e in app.errors)
                    # Let a single slow request hold the worker through one timer tick;
                    # dequeue only once with the newest snapshot.
                    f.mode="healthy"
                    await wait_for(lambda:f.socket,65)
                    await wait_for(lambda:not app._refresh_worker_running)
                    t=f.set("slow_old");f.http_action="stall6";await f.notify()
                    await wait_for(lambda:any(a=="stall6" for _,_,a in f.requests))
                    t=f.set("slow_final")
                    for j in range(3):
                        await f.notify(12)
                        await asyncio.sleep(.15)
                    await measure("slow_final",t,13)
                    assert got("slow_old") is not None
                    ix=next(i for i,x in enumerate(f.requests) if x[2]=="stall6")
                    measures["gets_after_stall_before_apply"]=sum(x[0]<=got("slow_final") for x in f.requests[ix+1:])
                    # Simulate a stuck fetch with production 15 s timeout and coalesced
                    # pending polls. A subsequent fresh snapshot should still converge.
                    await wait_for(lambda:not app._refresh_worker_running)
                    f.http_action="timeout";t=f.set("timed_old");await f.notify()
                    await wait_for(lambda:any(a=="timeout" for _,_,a in f.requests))
                    t=f.set("timed_final");await f.notify(12)
                    await measure("timed_final",t,20)
                    assert got("timed_old") is None
                    assert any(e[1]=="TimeoutError" for e in app.errors) or len(f.requests)>ix+2
                return {"interval":interval or 30,"measured_seconds":measures,"gets":len(f.requests),
                        "max_fixture_inflight":f.max_inflight,"ws_attempts":len(f.ws_events),
                        "errors":app.errors,"applied":app.applied,"requests":f.requests}
            finally:
                task.cancel();await asyncio.gather(task,return_exceptions=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("interval", type=int, choices=(0, 5),
                        help="0 keeps the native default; 5 requests a five-second fallback")
    args = parser.parse_args()
    with synthetic_wav() as path:
        print(json.dumps(await scenario(args.interval, path), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
