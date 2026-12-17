"""UI-independent receiver control loop.

``ReceiverCore`` owns everything that keeps a receiver in step with the
server: fallback polling, pushed mixes, sound preparation, vote chimes, room
layout and speaker presence.  It never touches a screen.  A host supplies a
small set of primitives, and two hosts exist:

- ``app.tui.CosoundPlayerApp`` -- the Textual TUI, whose ``App`` already
  provides them and which overrides the ``_show_*`` hooks to draw widgets.
- ``app.headless.HeadlessReceiver`` -- asyncio and threads, for a service
  with no terminal (systemd on a Raspberry Pi).

Host primitives: ``set_timer(delay, callback)`` and ``set_interval(interval,
callback)`` returning an object with ``stop()``; ``call_from_thread(fn,
*args)`` that runs ``fn`` on the host's event loop and waits for it;
``log(message)``; ``notify(message, timeout=...)``; and the worker starters
``_refresh_cosound_worker()`` (a thread running ``_run_refresh_loop``),
``_announce_outputs()`` (runs ``_announce_outputs_loop``) and
``_watch_live_updates()`` (runs ``_watch_live_updates_loop``).
"""

import asyncio
import os
import random
from threading import Lock
from urllib.error import HTTPError

from app.chime import load_vote_chime
from app.client import (
    announce_speakers,
    discard_vote_chime,
    get_latest_manifest,
    get_player_info,
    get_sound,
    get_vote_chime,
    prune_vote_chimes,
)
from app.conditioning import CONDITION_SAMPLE_RATE, condition_manifest
from app.live import watch_player_changes
from app.playback import PlaybackPlan
from app.status import AssetProgress, MAX_ITEMS
from app.sync import ServerClock, finite_number


ROOT_DIR = os.path.join(os.path.dirname(__file__), "..", "..")
CONDITIONED_DIR = os.path.join(ROOT_DIR, "conditioned")
REFRESH_INTERVAL = 30  # In Seconds
MIN_REFRESH_INTERVAL = 5  # Limit fallback polling to a safe API request rate.


def _refresh_missing_manifest_entries(
    api_key: str,
    manifest: dict,
    layers: list,
    target_fs: int | None,
    *, strict: bool = False, progress: AssetProgress | None = None,
) -> dict:
    """Download and condition newly referenced sounds into ``manifest``.

    The startup manifest contains only the collection assigned at that moment.
    A later cosound can legitimately reference a sound added to the collection,
    so refresh the remote manifest only when a polled layer is not already in the
    local one.  Conditioning just the missing subset avoids reprocessing known
    sounds during the polling loop.

    Returns ``{sound_id: reason}`` for whatever could not be prepared. A single
    unobtainable sound used to abort the whole refresh before any transition
    ran, which held playback on a stale revision while the programme moved on,
    so each one is reported here and the caller decides what the rest of the
    mix can still do.
    """
    # Outgoing layers are best-effort and do not replace the target report.
    progress = progress or AssetProgress()
    progress.begin(layers, manifest)
    missing_ids = tuple(
        dict.fromkeys(
            str(layer["sound_id"])
            for layer in layers
            if str(layer["sound_id"]) not in manifest
        )
    )
    if not missing_ids:
        return {}
    if target_fs is None:
        raise RuntimeError("Player output sample rate is unavailable")

    try:
        remote_manifest = get_latest_manifest(api_key)
    except Exception:
        progress.update(missing_ids, "failed", "manifest unavailable")
        raise
    unavailable, downloaded = {}, {}
    for sound_id in missing_ids:
        remote_path = remote_manifest.get(sound_id)
        if not remote_path:
            unavailable[sound_id] = "not in the server manifest"
            progress.update([sound_id], "failed", "missing from manifest")
            continue
        try:
            downloaded[sound_id] = get_sound(sound_id, remote_path)
        except Exception as error:
            unavailable[sound_id] = f"download failed: {error}"
            progress.update([sound_id], "failed", "download failed")

    if downloaded:
        options = {"strict": True} if strict else {}
        progress.update(downloaded, "conditioning")
        ready, failed = _condition_each(downloaded, target_fs, options)
        progress.update(ready, "ready")
        progress.update(failed, "failed", "conditioning failed")
        manifest.update(ready)
        unavailable.update(failed)
    return unavailable


def _condition_each(downloaded: dict, target_fs: int, options: dict) -> tuple:
    """Condition in one pass, falling back to isolate a failure; (ready, failed).

    The batch is tried first because conditioning a known-good set is the normal
    case. Only when it raises is the work repeated one sound at a time, so a
    single corrupt arrival cannot withhold the sounds beside it.
    """
    try:
        conditioned = condition_manifest(
            downloaded, CONDITIONED_DIR, target_fs, **options
        )
    except Exception as error:
        if len(downloaded) == 1:
            sound_id = next(iter(downloaded))
            return {}, {sound_id: f"conditioning failed: {error}"}
        ready, failed = {}, {}
        for sound_id, path in downloaded.items():
            one_ready, one_failed = _condition_each({sound_id: path}, target_fs, options)
            ready.update(one_ready)
            failed.update(one_failed)
        return ready, failed
    return (
        {sound_id: path for sound_id, path in conditioned.items() if path},
        {
            sound_id: "conditioning produced no audio"
            for sound_id in downloaded
            if not conditioned.get(sound_id)
        },
    )


def _queue_manifest_layers(manifest: dict, layers: list, player) -> None:
    """Queue every locally available layer and start its transition."""
    for layer in layers:
        local_path = manifest.get(str(layer["sound_id"]))
        if local_path:
            player.queue_sound(local_path, layer["gain"], sound_id=str(layer["sound_id"]))
    player.dequeue_cosound()


class ReceiverCore:
    """The receiver control loop, independent of any user interface."""

    def _init_receiver(self, api_key: str, manifest: dict, player, presence: dict | None = None) -> None:
        self.api_key = api_key
        self.manifest = manifest
        self.player = player
        self.presence = presence
        self._asset_progress = AssetProgress()
        self.player_info: dict = {}
        self._cosound_signature = None
        # Sounds the current revision wants but could not get yet.
        self._pending_sound_ids = set()
        self._last_gains: dict[str, float] = {}
        self._vote_chime_version: str | None = None
        self._state_refresh_interval_seconds = REFRESH_INTERVAL
        self._state_refresh_timer = None
        self._refresh_generation = 0
        self._refresh_worker_running = False
        self._refresh_lock = Lock()
        self._pending_mix = None
        self._http_refresh_pending = False
        self._live_status = "Connecting…"

    def _start_receiver(self) -> None:
        """Begin polling, live updates and presence; call once the host loop runs."""
        self._schedule_state_poll(self._state_refresh_interval_seconds)
        self.refresh_cosound()
        self._watch_live_updates()
        if self.presence is not None:
            self._announce_outputs()

    async def _announce_outputs_loop(self) -> None:
        online = False
        while True:
            delay = 25
            try:
                await asyncio.to_thread(announce_speakers, self.api_key, self.presence)
            except HTTPError as error:
                online = False
                # Existing deployments can be upgraded during this run.
                if error.code in (404, 405):
                    delay = 120
                else:
                    self.log(f"Speaker registration failed: {error}")
            except OSError as error:
                online = False
                self.log(f"Speaker registration failed: {error}")
            else:
                if not online:
                    self.refresh_cosound()
                online = True
            await asyncio.sleep(delay)

    async def _watch_live_updates_loop(self) -> None:
        # Runs on the host's event loop and is cancelled when the host stops.
        # HTTP, downloads, and audio remain in the refresh thread.
        clock = getattr(self.player, "clock", None)
        options = {"clock": clock} if isinstance(clock, ServerClock) else {}
        if self.presence and self.presence.get("instance_id") and hasattr(self.player, "get_audible"):
            options["receiver_status"] = self._receiver_status
        await watch_player_changes(
            self.api_key, self.refresh_cosound, self._show_live_status,
            on_vote=self.player.play_vote_chime,
            on_test_output=self._test_output,
            on_calibration=self._calibrate_output,
            on_calibration_quiet=getattr(self.player, "quiet_for_calibration", None),
            on_mix=self.refresh_cosound,
            **options,
        )

    def _receiver_status(self):
        revision, audible = self.player.get_audible()
        return {
            "instance_id": self.presence["instance_id"], "revision": revision,
            "assets": self._asset_progress.snapshot(), "audible": sorted(audible)[:MAX_ITEMS],
        }

    def _calibrate_output(self, instance_id, channels, times):
        if self.presence is None or instance_id != self.presence["instance_id"]:
            return
        if all(channel in self.presence["channels"] for channel in channels):
            self.player.schedule_calibration(channels, times)

    def _test_output(self, instance_id: str, channels: list[int]) -> None:
        """Play the room map's Test burst if it names this player's outputs."""
        if self.presence is None or instance_id != self.presence["instance_id"]:
            return
        if not channels or any(channel not in self.presence["channels"] for channel in channels):
            return
        try:
            self.player.test_output(channels)
        except ValueError as error:
            self.log(f"Speaker test ignored: {error}")
            return
        names = " + ".join(str(channel + 1) for channel in channels)
        self.notify(f"Testing output channel{'s' if len(channels) > 1 else ''} {names}", timeout=3)


    def _schedule_state_poll(self, interval: int) -> None:
        # Spread the first fallback check across receivers, then keep the configured cadence.
        delay = random.uniform(max(MIN_REFRESH_INTERVAL, interval / 2), interval * 1.5)

        def first_poll():
            if self._state_refresh_timer is timer:
                self._state_refresh_timer = self.set_interval(interval, self.refresh_cosound)
                self.refresh_cosound()

        timer = self.set_timer(delay, first_poll)
        self._state_refresh_timer = timer

    def _sync_state_refresh_interval(self, info: dict) -> None:
        """Apply a valid server-managed fallback poll interval, when present."""
        runtime = info.get("runtime")
        if not isinstance(runtime, dict):
            return
        interval = runtime.get("state_refresh_interval_seconds")
        if type(interval) is not int or interval < MIN_REFRESH_INTERVAL:
            return
        if interval == self._state_refresh_interval_seconds:
            return

        previous_timer = self._state_refresh_timer
        if previous_timer is None:
            self._state_refresh_interval_seconds = interval
            return
        self._schedule_state_poll(interval)
        previous_timer.stop()
        self._state_refresh_interval_seconds = interval

    # --- Periodic refresh (network + audio transition, off the UI thread) ---

    @staticmethod
    def _signature_of(info: dict) -> tuple:
        layers = tuple(
            sorted(
                (str(layer["sound_id"]), round(float(layer.get("gain", 1.0)), 4))
                for layer in info.get("layers", [])
            )
        )
        timing = info.get("playback_sync")
        revision = timing.get("revision") if isinstance(timing, dict) else None
        return (info.get("program_id"), layers, revision)

    def refresh_cosound(self, mix=None) -> None:
        """Request a refresh, coalescing requests that arrive during one."""
        with self._refresh_lock:
            if mix is None:
                self._http_refresh_pending = True
            else:
                newest = self._pending_mix or self.player_info
                if self._older_mix(mix, newest):
                    return
                self._pending_mix = mix
            self._refresh_generation += 1
            start_worker = not self._refresh_worker_running
            if start_worker:
                self._refresh_worker_running = True

        self._show_refreshing()
        if start_worker:
            self._refresh_cosound_worker()

    def _run_refresh_loop(self) -> None:
        """Run one refresh at a time and then process only the latest pending one."""
        stopped_normally = False
        try:
            while True:
                with self._refresh_lock:
                    generation = self._refresh_generation
                    mix = self._pending_mix
                    self._pending_mix = None
                    if mix is None:
                        self._http_refresh_pending = False

                try:
                    if mix is None:
                        self._run_refresh()
                    elif not self._older_mix(mix, self.player_info):
                        self._run_refresh({**self.player_info, **mix})
                except Exception as error:
                    self.call_from_thread(
                        self._show_refresh_error_if_latest, generation, error
                    )

                with self._refresh_lock:
                    if generation == self._refresh_generation and not self._http_refresh_pending:
                        self._refresh_worker_running = False
                        stopped_normally = True
                        return

                self.call_from_thread(self._show_refreshing)
        finally:
            # An unexpected worker failure must not leave future refreshes
            # permanently coalesced into a worker that no longer exists.
            if not stopped_normally:
                with self._refresh_lock:
                    self._refresh_worker_running = False

    @staticmethod
    def _older_mix(candidate, current):
        incoming = candidate.get("playback_sync") or {}
        installed = current.get("playback_sync") or {}
        if not isinstance(incoming, dict) or not isinstance(installed, dict):
            return False
        start, last = incoming.get("effective_at"), installed.get("effective_at")
        return finite_number(start) and finite_number(last) and start < last

    def _run_refresh(self, info=None) -> None:
        """Prepare a pushed mix or reconcile the whole room snapshot over HTTP."""
        if info is None:
            info = get_player_info(self.api_key)
            if info.get("playback_sync") and self._older_mix(info, self.player_info):
                return
            # Runtime policy is independent of optional audio preparation. Apply it
            # as soon as the authoritative snapshot arrives so a missing or corrupt
            # layer cannot indefinitely delay a changed fallback poll interval.
            self.call_from_thread(self._sync_state_refresh_interval, info)
            if self.presence and hasattr(self.player, "set_output_delay"):
                delays = (info.get("runtime") or {}).get("output_delays_ms") or {}
                self.player.set_output_delay(delays.get(self.presence["instance_id"], 0))

            # Program changes can bring a new chime even when a sound download
            # fails. Install it independently of the layer transition.
            try:
                self._sync_vote_chime(info)
            except Exception as error:
                self.log(f"Vote chime refresh failed: {error}")
        try:
            self.player.set_track_reverb(
                info.get("track_reverb"), enabled=info.get("program_effects_enabled", True)
            )
        except ValueError as error:
            self.log(f"Invalid track reverb settings: {error}")
        if self.presence is not None:
            try:
                self.player.set_spatial_room(info.get("spatial_room"), self.presence["instance_id"])
            except (KeyError, TypeError, ValueError) as error:
                self.log(f"Invalid room layout: {error}")
        manifest = dict(self.manifest)

        # Same cosound as last time: leave audio and the history list alone,
        # unless a sound it wanted is still outstanding and worth re-attempting.
        changed = self._signature_of(info) != self._cosound_signature
        if changed or self._pending_sound_ids:
            layers = info.get("layers", [])
            timing = info.get("playback_sync")
            plan = PlaybackPlan.parse(timing, layers) if timing is not None else None
            unavailable = _refresh_missing_manifest_entries(
                self.api_key,
                manifest,
                layers,
                CONDITION_SAMPLE_RATE,
                strict=plan is not None,
                progress=self._asset_progress,
            )
            if unavailable:
                reasons = ", ".join(
                    f"{sound_id} ({reason})"
                    for sound_id, reason in sorted(unavailable.items())
                )
                if not any(str(layer["sound_id"]) in manifest for layer in layers):
                    # Nothing from this revision can be heard. Raising leaves the
                    # signature unrecorded, which is what retries it, and leaves
                    # the mix that is already playing alone.
                    raise RuntimeError(f"Could not prepare sound(s) {reasons}")
                self.log(f"Transitioning without sound(s) {reasons}")

            if plan is not None:
                # A late join can reproduce a fade-out too when that asset is
                # still available. Removed library assets must not prevent it
                # joining the current, fully prepared target mix.
                try:
                    outgoing = _refresh_missing_manifest_entries(
                        self.api_key, manifest, timing.get("previous_layers", []),
                        CONDITION_SAMPLE_RATE,
                        strict=True,
                    )
                except Exception as error:
                    outgoing = {"": str(error)}
                if outgoing:
                    self.log(f"Previous mix assets unavailable: {outgoing}")

            # Audio loading stays on this worker thread. Since this is the only
            # refresh worker, an older transition always finishes before the
            # latest coalesced request is fetched and applied.
            self.manifest.update(manifest)
            try:
                if plan is None:
                    _queue_manifest_layers(self.manifest, layers, self.player)
                    skipped = ()
                else:
                    skipped = self.player.schedule_cosound(
                        self.manifest, layers, timing
                    ) or ()
            except Exception:
                targets = (str(layer["sound_id"]) for layer in layers if layer.get("gain"))
                self._asset_progress.update(targets, "failed", "audio load failed")
                raise
            # Retried on the next poll even though the signature is recorded,
            # so a readmitted sound joins without replaying the history entry.
            self._pending_sound_ids = set(unavailable) | set(skipped)
            self._asset_progress.update(self._pending_sound_ids, "failed", "audio load failed")

        # Textual waits for this UI callback to finish, so the worker cannot
        # begin a newer refresh until this state is visible.
        self.call_from_thread(self._apply_state, info, changed)

    def _sync_vote_chime(self, info: dict) -> None:
        """Install the snapshot's custom chime, preserving the last good one."""
        # Older `/player` responses (and the `/cosound` compatibility fallback)
        # do not know about this optional field.  They must not erase a custom
        # chime already loaded from a newer snapshot.
        if "chime" not in info:
            return
        descriptor = info.get("chime")
        if descriptor is None:
            descriptor = {}
        if not isinstance(descriptor, dict):
            raise ValueError("Invalid vote chime descriptor")

        # Level first, and outside everything below.  Volume is independent of
        # which file is installed -- it applies to the built-in tone too -- and
        # an admin who only moved this slider must not wait on, or be blocked
        # by, a download that the unchanged version would skip anyway.
        self._sync_vote_chime_volume(descriptor)

        remote_path = descriptor.get("url", "")
        version = descriptor.get("version", "")
        if remote_path == "" and version == "":
            if self._vote_chime_version is not None:
                self.player.set_vote_chime()
                self._vote_chime_version = None
            prune_vote_chimes()
            return
        if (
            not isinstance(remote_path, str)
            or not isinstance(version, str)
            or not version
        ):
            raise ValueError("Invalid vote chime descriptor")
        if version == self._vote_chime_version:
            return

        local_path = get_vote_chime(version, remote_path)
        try:
            prepared = load_vote_chime(local_path, self.player.fs)
        except Exception:
            # An interrupted old process or externally damaged cache file must
            # not poison this version forever.  A later refresh can fetch it
            # again while the current in-memory chime remains untouched.
            discard_vote_chime(version)
            raise
        # Downloading and decoding happen above, outside the audio lock.  Only
        # this small in-memory swap touches the real-time player.
        self.player.set_vote_chime(prepared)
        self._vote_chime_version = version
        prune_vote_chimes(version)

    def _sync_vote_chime_volume(self, descriptor: dict) -> None:
        """Apply the program's chime level, ignoring a snapshot that omits it."""
        if "volume" not in descriptor:
            return
        volume = descriptor.get("volume")
        if isinstance(volume, bool) or not isinstance(volume, (int, float)):
            raise ValueError("Invalid vote chime volume")
        self.player.set_vote_chime_volume(volume)

    def _show_refresh_error_if_latest(
        self, generation: int, error: Exception
    ) -> None:
        with self._refresh_lock:
            if generation != self._refresh_generation:
                return
            self._show_refresh_error(error)

    # --- Synchronized timing ---

    def _poll_timing(self) -> str | None:
        """Re-anchor the player's device clock and describe synchronized timing.

        Hosts must call this several times a second. ``get_sync_status`` is
        where the player re-reads its stream clock, and a synchronized
        timeline stays deliberately silent until it has a fresh anchor. Returns
        ``None`` when there is no synchronized timeline to describe.
        """
        if not isinstance(getattr(self.player, "clock", None), ServerClock):
            return None
        timing = self.player.get_sync_status()
        if not timing["timeline_active"]:
            return None
        if not timing["clock_ready"]:
            return "syncing clock…"
        if not timing["dac_timing_available"]:
            return "output timing unavailable"
        return "timing active"

    # --- State the hosts display ---

    def _apply_state(self, info: dict, changed: bool) -> None:
        """Record an applied snapshot; runs on the host loop via call_from_thread."""
        self.player_info = info
        self._show_player_info(info)
        layers = info.get("layers", [])
        if not changed:
            self._show_layers_updated(layers)
            return
        self._cosound_signature = self._signature_of(info)
        previous_gains = self._last_gains
        self._last_gains = {
            str(layer["sound_id"]): float(layer.get("gain", 1.0)) for layer in layers
        }
        self._show_new_cosound(layers, previous_gains)

    # --- Display hooks. These defaults log; the TUI overrides them. ---

    def _show_live_status(self, status: str) -> None:
        if status != self._live_status:
            self.log(f"Live updates: {status}")
        self._live_status = status

    def _show_refreshing(self) -> None:
        pass

    def _show_refresh_error(self, error: Exception) -> None:
        self.log(f"Refresh failed: {error}")

    def _show_player_info(self, info: dict) -> None:
        pass

    def _show_layers_updated(self, layers: list) -> None:
        pass

    def _show_new_cosound(self, layers: list, previous_gains: dict) -> None:
        if not layers:
            self.log("Now playing: nothing")
            return
        described = ", ".join(
            f"{layer.get('title') or 'Sound ' + str(layer['sound_id'])}"
            f" @ {float(layer.get('gain', 1.0)):.2f}"
            for layer in layers
        )
        self.log(f"Now playing {len(layers)} layer(s): {described}")
