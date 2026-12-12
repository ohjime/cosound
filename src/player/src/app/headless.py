"""Run the receiver with no user interface, for a service with no terminal.

``HeadlessReceiver`` hosts ``ReceiverCore`` on a plain asyncio loop: the same
polling, pushed mixes, presence and vote chimes as the TUI, without importing
Textual or redrawing anything. That keeps the CPU (and the GIL) free for the
audio callback on small boards such as a Raspberry Pi 3. Status goes to
stdout, which systemd sends to the journal.

It stops on SIGTERM or SIGINT. An unexpected failure in the refresh worker
stops it with a non-zero exit, as the TUI does, so a supervisor restarts it.
"""

import asyncio
import concurrent.futures
import signal
import sys
import threading
import traceback
from datetime import datetime

from app.receiver import ReceiverCore

# How often to re-anchor the device clock (the TUI does it at its 15 Hz meter rate).
TIMING_INTERVAL = 0.25


class _Timer:
    """A one-shot or repeating callback on the receiver's event loop."""

    def __init__(self, receiver, delay: float, callback, repeat: bool) -> None:
        self._receiver = receiver
        self._loop = receiver._loop
        self._delay = delay
        self._callback = callback
        self._repeat = repeat
        self._stopped = False
        self._next = self._loop.time() + delay
        self._handle = self._loop.call_at(self._next, self._fire)

    def _fire(self) -> None:
        if self._stopped:
            return
        if self._repeat:
            # Fixed rate: a slow callback does not push later ticks back.
            self._next = max(self._next + self._delay, self._loop.time())
            self._handle = self._loop.call_at(self._next, self._fire)
        else:
            self._stopped = True
        try:
            self._callback()
        except Exception:
            self._receiver.log(f"Timer callback failed:\n{traceback.format_exc()}")

    def stop(self) -> None:
        self._stopped = True
        self._handle.cancel()


class HeadlessReceiver(ReceiverCore):
    def __init__(self, api_key: str, manifest: dict, player, presence: dict | None = None) -> None:
        self._init_receiver(api_key, manifest, player, presence)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None
        self._stopping: asyncio.Event | None = None
        self._tasks: set[asyncio.Task] = set()
        self._timing_status: str | None = None
        self.exit_code = 0

    # --- Host primitives used by ReceiverCore ---

    def log(self, message) -> None:
        print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}", flush=True)

    def notify(self, message, **_) -> None:
        self.log(message)

    def set_timer(self, delay: float, callback) -> _Timer:
        return _Timer(self, delay, callback, repeat=False)

    def set_interval(self, interval: float, callback) -> _Timer:
        return _Timer(self, interval, callback, repeat=True)

    def call_from_thread(self, callback, *args, **kwargs):
        """Run ``callback`` on the loop and wait for it, like Textual's."""
        if threading.get_ident() == self._loop_thread:
            raise RuntimeError("call_from_thread must not be called from the loop thread")
        done = concurrent.futures.Future()

        def run() -> None:
            try:
                done.set_result(callback(*args, **kwargs))
            except BaseException as error:
                done.set_exception(error)

        self._loop.call_soon_threadsafe(run)
        return done.result()

    def _refresh_cosound_worker(self) -> None:
        threading.Thread(target=self._refresh_thread, name="refresh", daemon=True).start()

    def _announce_outputs(self) -> None:
        self._spawn(self._announce_outputs_loop(), "speaker presence")

    def _watch_live_updates(self) -> None:
        self._spawn(self._watch_live_updates_loop(), "live updates")

    def _watch_timing(self) -> None:
        timing = self._poll_timing()
        if timing != self._timing_status:
            self._timing_status = timing
            if timing:
                self.log(f"Synchronized timing: {timing}")

    # --- Running ---

    def _refresh_thread(self) -> None:
        try:
            self._run_refresh_loop()
        except Exception:
            if self._loop.is_closed():
                return  # Shutting down: the loop it reports to is gone.
            self.log(f"Refresh worker failed:\n{traceback.format_exc()}")
            try:
                self._loop.call_soon_threadsafe(self.stop, 1)
            except RuntimeError:
                pass

    def _spawn(self, coroutine, name: str) -> None:
        task = self._loop.create_task(coroutine, name=name)
        self._tasks.add(task)

        def finished(task: asyncio.Task) -> None:
            self._tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                error = task.exception()
                trace = "".join(traceback.format_exception(error))
                self.log(f"{name} stopped:\n{trace}")

        task.add_done_callback(finished)

    def stop(self, exit_code: int = 0) -> None:
        """Stop the receiver; must run on the loop thread."""
        self.exit_code = self.exit_code or exit_code
        if self._stopping is not None:
            self._stopping.set()

    async def run_async(self) -> int:
        self._loop = asyncio.get_running_loop()
        self._loop_thread = threading.get_ident()
        self._stopping = asyncio.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            try:
                self._loop.add_signal_handler(signum, self.stop)
            except (NotImplementedError, RuntimeError):
                pass  # Windows: Ctrl+C still raises KeyboardInterrupt.
        self.log("Receiver started (headless)")
        self._start_receiver()
        timing = self.set_interval(TIMING_INTERVAL, self._watch_timing)
        await self._stopping.wait()
        timing.stop()
        if self._state_refresh_timer is not None:
            self._state_refresh_timer.stop()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.log("Receiver stopped")
        return self.exit_code

    def run(self) -> int:
        try:
            return asyncio.run(self.run_async())
        except KeyboardInterrupt:
            return 0


def run_headless(api_key: str, manifest: dict, player, presence: dict | None) -> None:
    code = HeadlessReceiver(api_key, manifest, player, presence).run()
    sys.stdout.flush()
    if code:
        raise SystemExit(code)
