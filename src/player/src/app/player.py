from abc import ABC, abstractmethod
import random
import threading
from time import monotonic
import numpy as np
import sounddevice as sd
import soundfile as sf

from app.devices import detect_output, list_output_devices
from app.layout import infer_layout, default_source_azimuths
from app.spatial import make_renderer
from app.reverb import FDNReverb
from app.room import RoomGains, RoomPanner, off_channels
from app.conditioning import _resample as resample_audio
from app.sync import ServerClock
from app.playback import PlaybackPlan, loop_chunk
from app.output_test import (
    OUTPUT_TEST_PEAK_CEILING,
    OUTPUT_TEST_RMS_RATIO,
    prepare_output_test,
)
from app.chime import (
    VOTE_CHIME_DEFAULT_VOLUME,
    VOTE_CHIME_DOWNVOTE_DEGREES,
    VOTE_CHIME_MAX_RATIO,
    VOTE_CHIME_OUTPUT_CEILING,
    VOTE_CHIME_RMS_FLOOR,
    VOTE_CHIME_RMS_SECONDS,
    VOTE_CHIME_UPVOTE_DEGREES,
    chime_loudness,
    vote_chime_scale,
)


# A track the shared timeline considers long-settled is still brand new to this
# process: joining a running room, or rejoining after a download, would other-
# wise open at full gain mid-loop. Phase stays bound to the server epoch; only
# the gain envelope is anchored locally, so a slow entry never costs sync.
LOCAL_ENTRY_FADE_SECONDS = 15.0
# Longer than any normal buffer interval, short enough that a real outage is
# caught on the first buffer back.
RESUME_GAP_SECONDS = 1.0
# 16 dB above the original chirp, still with 6 dB of digital headroom.
CALIBRATION_CHIRP_PEAK = 0.50
MAX_CALIBRATION_DELAY_MS = 250


def _levels_of(buffers, sample_rate):
    """Measure a prepared scale: (peak sample, loudest short-window RMS).

    Both come from the loudest degree rather than from each degree separately,
    so re-levelling moves the whole scale together and leaves the balance
    between its degrees as the chime was designed.
    """
    sounding = [buffer for buffer in buffers if len(buffer)]
    if not sounding:
        return 0.0, 0.0
    peak = max(float(np.max(np.abs(buffer))) for buffer in sounding)
    loudness = max(chime_loudness(buffer, sample_rate) for buffer in sounding)
    return peak, loudness


class CommunalPlayer(ABC):
    @abstractmethod
    def queue_sound(self, sound_path, gain, sound_id=None):
        raise NotImplementedError

    @abstractmethod
    def dequeue_cosound(self):
        raise NotImplementedError


class SoundDevicePlayer(CommunalPlayer):
    @staticmethod
    def available_output_devices():
        return list_output_devices()

    def __init__(
        self,
        channels=0,
        fs=None,
        fade_time_ms=8000,
        blocksize=1024,
        latency=0.1,
        master_gain=0.7,
        device=None,
        layout_override=None,
        reverb_room=0.5,
        reverb_amount=0.35,
        rotation_deg_per_s=0.0,
    ):
        # --- Resolve and probe the output device (auto-detect, see devices.py) ---
        self.device_obj = detect_output(device)
        if channels and int(channels) > 0:
            requested = int(channels)
            # An assumed count is a guess, not a ceiling — a plugin device will
            # accept whatever we ask for, so an explicit request wins outright.
            self.device_obj.channels = (
                requested
                if self.device_obj.channels_assumed
                else min(requested, self.device_obj.channels)
            )
            self.device_obj.channels_assumed = False
        self.device = self.device_obj.index
        self.device_info = self.device_obj.raw or {"name": self.device_obj.name}
        self.channels = self.device_obj.channels
        # Default to the device's own sample rate unless overridden.
        self.fs = int(fs) if fs else int(self.device_obj.samplerate)
        self.master_gain = float(master_gain)

        # --- Infer speaker layout and build the spatial renderer + reverb ---
        self.layout = infer_layout(self.device_obj, layout_override)
        self.renderer = make_renderer(
            self.layout, self.fs, rotation_deg_per_s=rotation_deg_per_s
        )
        self._program_effects_enabled = True
        self._default_reverb_send = 1.0
        self._sound_reverb_sends = {}
        self._reverb_fade_samples = max(1, round(self.fs * 0.05))
        self.reverb = FDNReverb(
            self.channels, self.fs, room=reverb_room, amount=reverb_amount
        )

        fade_time_sec = fade_time_ms / 1000.0
        if fade_time_sec <= 0:
            self.fade_samples = 1
        else:
            self.fade_samples = max(1, int(self.fs * fade_time_sec))

        # State Management
        self.active_tracks = {}
        self.pending_queue = {}
        self.lock = threading.Lock()
        self.muted = False
        self.levels = {}
        self.last_status = None
        self.clock = ServerClock()
        self._sync_plans = []
        self._room_plan = None
        self._room_panner = RoomPanner(self.fs, self.layout)
        self._scheduled_chimes = []
        self._dac_timing_available = False
        self._audio_clock_anchor = None
        self._last_callback_at = None
        # One finished buffer per degree of the scale in app.chime, plus a
        # cursor into whichever degree each in-flight acknowledgement is using.
        self._default_vote_chime = vote_chime_scale(self.fs)
        self._vote_chime = self._default_vote_chime
        self._vote_chime_positions = []
        self._vote_chime_degree = -1
        # A one-shot is levelled against the soundscape it interrupts rather
        # than against full scale, so an acknowledgement keeps the same
        # prominence in a sparse mix and a dense one.  That needs how loud the
        # prepared buffers actually are, measured once here, and a slow average
        # of the mix, maintained by the callback.
        self._vote_chime_peak, self._vote_chime_loudness = _levels_of(
            self._default_vote_chime, self.fs
        )
        self._vote_chime_volume = VOTE_CHIME_DEFAULT_VOLUME
        self._mix_rms = 0.0

        # Source positions for layered tracks (AAS used an even 45° spread).
        self._positions = default_source_azimuths(8)
        self._pos_idx = 0

        # Initialize Stream. The callback is Python, so it must take the GIL,
        # and any thread holding it (the TUI, GC, a backgrounded app losing its
        # core) delays the real-time thread. PortAudio's "high" latency is only
        # ~44 ms on CoreAudio, two blocks, and a missed deadline is an audible
        # skipped cycle. Ambient loops don't need low latency, and
        # outputBufferDacTime already includes it, so synchronization is
        # unaffected by a deeper buffer.
        self.stream = sd.OutputStream(
            samplerate=self.fs,
            channels=self.channels,
            device=self.device,
            callback=self._audio_callback,
            blocksize=blocksize,
            latency=latency,
            dtype="float32",
        )
        self.stream.start()
        self._capture_audio_clock()

    # --- Controls -----------------------------------------------------------

    def set_master_gain(self, gain):
        with self.lock:
            self.master_gain = max(0.0, min(1.0, float(gain)))

    def play_vote_chime(self, pleasant=None, *, play_at=None, vote_id=None):
        """Start a one-shot on the existing output, independently of mix changes."""
        with self.lock:
            if pleasant == 0 and type(pleasant) is int:
                degrees = VOTE_CHIME_DOWNVOTE_DEGREES
            elif pleasant == 1 and type(pleasant) is int:
                degrees = VOTE_CHIME_UPVOTE_DEGREES
            else:
                degrees = range(len(self._vote_chime))
            if play_at is not None and type(vote_id) is int:
                # Every replica chooses the same voice, regardless of missed
                # votes or when this process was started.
                degree = degrees[vote_id % len(degrees)]
                self._scheduled_chimes = self._scheduled_chimes[-7:] + [(degree, play_at)]
                return
            # Pick freely within the consonant set, avoiding an immediate repeat.
            choices = [degree for degree in degrees if degree != self._vote_chime_degree]
            self._vote_chime_degree = random.choice(choices)
            # Bound burst cost while allowing new taps to sound immediately.
            self._vote_chime_positions = self._vote_chime_positions[-7:] + [
                (self._vote_chime_degree, 0)
            ]

    def set_output_delay(self, milliseconds):
        if type(milliseconds) in (float, int) and 0 <= milliseconds <= MAX_CALIBRATION_DELAY_MS:
            self._calibration_delay_s = milliseconds / 1000.0

    def quiet_for_calibration(self, start, end):
        """Duck only the program audio for a bounded server-clock window."""
        now = self.clock.server_time()
        if now is not None and now - 1 <= start < end <= now + 20 and end - start <= 8:
            self._calibration_quiet = (start, end)

    def schedule_calibration(self, channels, times):
        """Generate matched chirps off the audio thread."""
        now = self.clock.server_time()
        if now is None or not getattr(self, "_dac_timing_available", False):
            return
        end = 0.065
        t = np.arange(round(self.fs * end)) / self.fs
        tone = (CALIBRATION_CHIRP_PEAK * np.sin(2 * np.pi * (800 * t + 800 / end * t**2))
                * np.hanning(len(t))).astype(np.float32)
        active = [t for t in times if now + 0.12 < t < now + 20]
        if not active:
            return
        with self.lock:
            self._calibration_queue = [(t, tuple(dict.fromkeys(channels)), tone) for t in active]

    def test_output(self, channels):
        """Sound the identification burst on one speaker's channels, alone.

        A grouped speaker names several channels; they share the level one
        channel would get. A new request restarts the burst, on whichever
        speaker it names, so stepping through speakers never plays two at once.
        """
        channels = tuple(channels)
        if not channels or len(set(channels)) != len(channels) or any(
            type(channel) is not int or not 0 <= channel < self.channels for channel in channels
        ):
            raise ValueError("No such output channel")
        prepared = getattr(self, "_output_test_burst", None)
        if prepared is None:
            # Built off the audio thread, once, on first use.
            prepared = prepare_output_test(self.fs)
        with self.lock:
            self._output_test_burst = prepared
            self._output_test = (list(channels), 0)

    def set_vote_chime(self, samples=None):
        """Atomically install a prepared one-shot, or reset to the built-in tone."""
        if samples is None:
            prepared = self._default_vote_chime
        else:
            base = np.asarray(samples)
            if base.ndim != 1 or base.size == 0:
                raise ValueError("Vote chime must be a non-empty mono buffer")
            if not np.isfinite(base).all():
                raise ValueError("Vote chime contains non-finite samples")
            # Repitch the whole scale here, off the audio thread.  This also
            # copies, so a caller cannot mutate data the callback is reading.
            prepared = vote_chime_scale(self.fs, base)
        peak, loudness = _levels_of(prepared, self.fs)
        with self.lock:
            self._vote_chime = prepared
            self._vote_chime_peak = peak
            self._vote_chime_loudness = loudness
            # A playback cursor into the old buffers may be beyond the end of a
            # shorter replacement.  Dropping an in-flight acknowledgement makes
            # the swap safe; the next vote starts the new sound immediately.
            self._vote_chime_positions = []
            self._scheduled_chimes = []

    def set_vote_chime_volume(self, volume):
        """Set how loud an acknowledgement is against the mix, from 0 to 1."""
        volume = float(volume)
        if not np.isfinite(volume):
            raise ValueError("Vote chime volume must be a finite number")
        with self.lock:
            self._vote_chime_volume = max(0.0, min(1.0, volume))

    def set_muted(self, muted):
        with self.lock:
            self.muted = bool(muted)

    def toggle_mute(self):
        with self.lock:
            self.muted = not self.muted
            return self.muted

    def set_reverb(self, room=None, amount=None):
        if room is not None:
            self.reverb.set_room(room)
        if amount is not None:
            self.reverb.set_amount(amount)

    def get_levels(self):
        """Latest per-track output peaks as {sound_path: peak in [0, 1]}."""
        with self.lock:
            return dict(self.levels)

    def get_audible(self):
        """Sample the effective timeline and locally routed, non-silent tracks.

        The callback replaces levels and panner gains wholesale. Read those
        snapshots without taking the audio lock or doing work in the callback.
        """
        last = self._last_callback_at
        if last is None or monotonic() - last > RESUME_GAP_SECONDS:
            return None, set()
        plans = self._sync_plans
        now = self.clock.server_time()
        revision = None
        if plans:
            # The callback retires the first plan as the next one takes effect.
            plan = plans[0]
            if (not self._dac_timing_available or now is None
                    or now - getattr(self, "_calibration_delay_s", 0.0) < plan.effective_at):
                return None, set()
            revision = plan.revision
        off = getattr(self, "_off_channels", ())
        quiet = getattr(self, "_calibration_quiet", None)
        if (self.muted or not self.master_gain or all(c in off for c in self.layout.positional)
                or (quiet and now is not None and quiet[0] <= now < quiet[1])):
            return revision, set()
        gains = self._room_panner.last_gains if plans and self._room_plan else None
        audible = set()
        for path, peak in self.levels.items():
            key = self.active_tracks.get(path, {}).get("sound_id")
            if peak > 0 and key and (gains is None or np.any(gains.get(key, ()))):
                audible.add(int(key))
        return revision, audible

    # --- Queueing -----------------------------------------------------------

    def queue_sound(self, sound_path, gain, sound_id=None):
        """Prepares a sound to be transitioned into the mix."""
        key = str(sound_id) if sound_id is not None else None
        with self.lock:
            self.pending_queue[str(sound_path)] = (float(gain), key)

    def _assign_azimuth(self):
        if not self._positions:
            return 0.0
        az = self._positions[self._pos_idx % len(self._positions)]
        self._pos_idx += 1
        return az

    def dequeue_cosound(self):
        """Triggers the transition: fades out old tracks and fades in new ones."""
        with self.lock:
            # A rolling server downgrade can remove the optional timeline.
            # Convert existing tracks before returning to the legacy mixer.
            plans = getattr(self, "_sync_plans", [])
            if plans:
                now = self.clock.server_time()
                for track in self.active_tracks.values():
                    gain = 0.0
                    if now is not None:
                        for plan in plans:
                            if now >= plan.effective_at:
                                gain = float(plan.gains(track.get("sound_id"), np.array([now]))[0])
                    track.update(ptr=int(track.get("sync_ptr", 0)),
                                 curr_gain=gain, target_gain=gain)
                self._sync_plans = []
            pending = dict(self.pending_queue)
            self.pending_queue = {}

            # Any track currently playing that ISN'T in the new queue fades to 0.
            for path in list(self.active_tracks.keys()):
                if path not in pending:
                    self.active_tracks[path]["target_gain"] = 0.0

        if not pending:
            return

        # Load audio outside the lock to avoid blocking the real-time callback.
        new_tracks = {}
        for path, (target_gain, sound_id) in pending.items():
            data, sr = sf.read(path, dtype="float32", always_2d=True)
            if sr != self.fs:
                data = resample_audio(data, sr, self.fs)
            if data.size == 0:
                continue
            new_tracks[path] = {
                "data": data,
                "ptr": 0,
                "sound_id": sound_id,
                "curr_gain": 0.0,
                "target_gain": float(target_gain),
            }

        with self.lock:
            for path, (target_gain, sound_id) in pending.items():
                track = self.active_tracks.get(path)
                if track:
                    track["target_gain"] = float(target_gain)
                    if sound_id is not None:
                        track["sound_id"] = sound_id
                    continue
                new_track = new_tracks.get(path)
                if new_track:
                    new_track["azimuth"] = self._assign_azimuth()
                    self.active_tracks[path] = new_track

    def schedule_cosound(self, manifest, layers, descriptor):
        """Prepare a server timeline off the audio thread, then install atomically."""
        plan = PlaybackPlan.parse(descriptor, layers)
        with self.lock:
            newest = self._sync_plans[-1] if self._sync_plans else None
            if newest is not None and plan.effective_at < newest.effective_at:
                return None
            # An installed revision is reprocessed only to admit sounds that
            # were unobtainable when it arrived; its timeline stays as it is.
            readmitting = newest is not None and plan.revision == newest.revision
            existing = dict(self.active_tracks)
        prepared, skipped = {}, []
        for sound_id in plan.previous.keys() | plan.target.keys():
            if not (plan.previous.get(sound_id) or plan.target.get(sound_id)):
                continue
            path = manifest.get(sound_id)
            if not path:
                if plan.target.get(sound_id):
                    skipped.append(sound_id)
                continue
            path = str(path)
            track = existing.get(path)
            if track and track.get("sound_id") == sound_id and "duration" in track:
                prepared[path] = track
                continue
            try:
                data, sr = sf.read(path, dtype="float32", always_2d=True)
                if not len(data) or not np.isfinite(data).all():
                    raise ValueError(f"Invalid synchronized sound {sound_id}")
            except Exception:
                if plan.target.get(sound_id):
                    skipped.append(sound_id)
                continue
            duration = len(data) / sr
            if sr != self.fs:
                data = resample_audio(data, sr, self.fs)
            prepared[path] = {
                "data": data, "duration": duration, "sound_id": sound_id,
                "azimuth": self._positions[int(sound_id) % len(self._positions)],
                # Keep this track's own deadline even if another revision queues
                # before the first timed buffer. A fade-out alone stays descending.
                "scheduled_at": plan.effective_at,
                "force_entry_fade": bool(plan.previous.get(sound_id)),
                "entry_fade": (
                    LOCAL_ENTRY_FADE_SECONDS if plan.target.get(sound_id) else 0.0
                ),
                "entry_at": None,
            }
        if skipped and not any(
            plan.target.get(track.get("sound_id")) for track in prepared.values()
        ):
            # Not one audible layer of this revision could be loaded, so there is
            # nothing to transition to. Refuse rather than silence the room, and
            # leave the playing timeline for the caller to retry.
            raise ValueError(
                f"No synchronized sound available for revision {plan.revision}: "
                + ", ".join(sorted(skipped))
            )
        with self.lock:
            if readmitting:
                # Only genuinely new paths; the timeline already governs the rest.
                self.active_tracks.update(
                    {path: track for path, track in prepared.items()
                     if path not in self.active_tracks}
                )
            elif not self.clock.ready or not self._dac_timing_available:
                # Nothing synchronized is audible yet. An unavailable clock
                # or driver must not accumulate every revision and audio file.
                self.active_tracks = prepared
                self._sync_plans = [plan]
            else:
                self.active_tracks.update(prepared)
                # Keep earlier queued deadlines until the callback passes them.
                self._sync_plans.append(plan)
        return skipped

    def set_track_reverb(self, descriptor, *, enabled=True):
        """Replace the program's sends without touching the playback timeline."""
        if type(enabled) is not bool:
            raise ValueError("Program effects enabled must be a boolean")
        if descriptor is None or not enabled:
            default, sounds = float(enabled), {}
        else:
            if not isinstance(descriptor, dict):
                raise ValueError("Invalid track reverb settings")
            default = descriptor.get("default")
            sounds = descriptor.get("sounds")
            if not isinstance(sounds, dict) or any(
                type(level) not in (float, int) or not 0 <= level <= 1
                for level in (default, *sounds.values())
            ):
                raise ValueError("Reverb sends must be between 0 and 1")
        with self.lock:
            self._program_effects_enabled = enabled
            self._default_reverb_send = default
            self._sound_reverb_sends = dict(sounds)

    def _reverb_send(self, track, frames):
        """Ramp an edited send at audio rate; new layers start at their saved level."""
        target = self._sound_reverb_sends.get(track.get("sound_id"), self._default_reverb_send)
        current = track.get("reverb_send", target)
        if current == target or not frames:
            track["reverb_send"] = current
            return current
        delta = target - current
        steps = np.arange(1, frames + 1, dtype=np.float32) / self._reverb_fade_samples
        envelope = current + np.sign(delta) * np.minimum(steps, abs(delta))
        track["reverb_send"] = float(envelope[-1]) if steps[-1] < abs(delta) else target
        return envelope

    def set_spatial_room(self, snapshot, instance_id):
        plan = RoomGains.from_snapshot(snapshot, instance_id, self.channels)
        off = [channel for channel in off_channels(snapshot, instance_id) if channel < self.channels]
        if off != getattr(self, "_off_channels", []):
            # The local renderer re-spreads its field over the channels left on;
            # the room mix already has none of these outputs in its snapshot.
            self.renderer.set_active([c for c in range(self.channels) if c not in off])
        with self.lock:
            self._room_plan = plan
            self._off_channels = off

    def get_sync_status(self):
        """Diagnostics describe the estimate, not measured acoustic accuracy."""
        self._capture_audio_clock()
        with self.lock:
            return {
                "clock_ready": self.clock.ready,
                "timeline_active": bool(self._sync_plans),
                "dac_timing_available": self._dac_timing_available,
                "phase_error_ms": max((abs(t.get("sync_error_ms", 0))
                                       for t in self.active_tracks.values()), default=0),
            }

    def _capture_audio_clock(self):
        """Bridge the device clock off the callback, where PortAudio allows it.

        Called by the existing UI meter timer. Bracketing bounds scheduling
        jitter; skip delayed readings instead of moving all audible samples.
        """
        before = monotonic()
        try:
            stream_time = self.stream.time
        except sd.PortAudioError:
            self._audio_clock_anchor = None
            return
        after = monotonic()
        if np.isfinite(stream_time) and after - before <= 0.001:
            self._audio_clock_anchor = (stream_time, (before + after) / 2)

    def _server_output_time(self, timing):
        clock = getattr(self, "clock", None)
        if clock is None or timing is None:
            return None
        current = float(timing.currentTime)
        dac = float(timing.outputBufferDacTime)
        anchor = getattr(self, "_audio_clock_anchor", None)
        valid = (anchor is not None and np.isfinite(current) and np.isfinite(dac)
                 and dac > 0 and dac >= current)
        self._dac_timing_available = bool(valid)
        if not valid:
            return None
        # Python/GIL delays after PortAudio invoked us do not change this
        # deadline. No PortAudio API is called on the real-time audio thread.
        return clock.server_time(anchor[1] + dac - anchor[0])

    def _local_entry_envelope(self, track, times):
        """Scale a locally arriving track from silence to its timeline gain.

        The shared timeline can place a transition far enough in the past that
        its own fade has already elapsed, which is exactly the case for a late
        download, a player joining a running room, and a device returning from
        sleep. Multiplying keeps the result monotonic from zero and leaves a
        later server fade intact, and the factor is identically 1 once spent.
        """
        fade = track.get("entry_fade") or 0.0
        if fade <= 0:
            return 1.0
        entry_at = track.get("entry_at")
        if entry_at is None:
            # Use DAC time, since the clock may not be ready at install. An
            # on-time start from silence follows the server alone, even a cut.
            if not track["force_entry_fade"] and times[0] <= track["scheduled_at"]:
                track["entry_fade"] = 0.0
                return 1.0
            entry_at = max(times[0], track["scheduled_at"])
            track["entry_at"] = entry_at
        if times[-1] >= entry_at + fade:
            track["entry_fade"] = 0.0
        return np.clip((times - entry_at) / fade, 0.0, 1.0)

    def _rearm_local_entry(self):
        """Re-enter every track from silence after the output stream gapped."""
        for track in self.active_tracks.values():
            if track.get("sound_id") is None:
                continue
            track["force_entry_fade"] = True
            track["entry_fade"] = LOCAL_ENTRY_FADE_SECONDS
            track["entry_at"] = None

    def _synchronized_sources(self, frames, server_time):
        if server_time is None:
            return [], {}
        times = server_time + np.arange(frames) / self.fs
        plans = self._sync_plans
        sources, levels = [], {}
        for path, track in list(self.active_tracks.items()):
            sound_id = track.get("sound_id")
            if sound_id is None or "duration" not in track:
                del self.active_tracks[path]
                continue
            gain = np.zeros(frames)
            for plan in plans:
                mask = times >= plan.effective_at
                gain[mask] = plan.gains(sound_id, times[mask])
            gain = gain * self._local_entry_envelope(track, times)
            # Loop origins stay fixed across gain changes, removals and rejoins.
            chunk = loop_chunk(track, frames, server_time, plans[-1].epoch, self.fs)
            signal = (chunk * gain[:, None]).astype(np.float32)
            sources.append({
                "signal": signal, "azimuth": track["azimuth"], "sound_id": sound_id,
                "reverb_send": self._reverb_send(track, frames),
            })
            levels[path] = float(np.max(np.abs(signal))) if frames else 0.0

        # Retain the active envelope and future deadlines, not the entire run.
        while len(plans) > 1 and plans[1].effective_at <= server_time:
            plans.pop(0)
        needed = set()
        for plan in plans:
            needed.update(key for key, gain in plan.target.items() if gain)
            if server_time < plan.effective_at + plan.fade_seconds:
                needed.update(key for key, gain in plan.previous.items() if gain)
        for path, track in list(self.active_tracks.items()):
            if track.get("sound_id") not in needed:
                del self.active_tracks[path]
        return sources, levels

    # --- Real-time audio ----------------------------------------------------

    def _audio_callback(self, outdata, frames, time, status):
        """The real-time audio thread: gain-ramp tracks, then spatialise+reverb."""
        if status:
            self.last_status = status

        # Buffers arrive every frames/fs seconds, so a gap this long is the
        # stream having stopped — sleep, a driver stall, a device change. The
        # loop phase is recovered from shared time either way; without this the
        # room would snap back at full gain the instant the device returns.
        arrived = monotonic()
        previous = getattr(self, "_last_callback_at", None)
        gapped = previous is not None and arrived - previous > RESUME_GAP_SECONDS
        self._last_callback_at = arrived

        server_time = self._server_output_time(time)
        if server_time is not None:
            server_time -= getattr(self, "_calibration_delay_s", 0.0)

        sources = []
        levels = {}

        with self.lock:
            chime = np.zeros(frames, dtype=np.float32)
            remaining = []
            for degree, position in self._vote_chime_positions:
                voice = self._vote_chime[degree]
                count = min(frames, len(voice) - position)
                chime[:count] += voice[position:position + count]
                if position + count < len(voice):
                    remaining.append((degree, position + count))
            self._vote_chime_positions = remaining
            if server_time is not None:
                scheduled = []
                for degree, play_at in getattr(self, "_scheduled_chimes", []):
                    voice = self._vote_chime[degree]
                    position = round((server_time - play_at) * self.fs)
                    start = max(0, -position)
                    end = min(frames, len(voice) - position)
                    if end > start:
                        chime[start:end] += voice[position + start:position + end]
                    if position + frames < len(voice):
                        scheduled.append((degree, play_at))
                self._scheduled_chimes = scheduled
            calibration = []
            if server_time is not None and getattr(self, "_calibration_queue", None):
                pending = []
                for when, channels, tone in self._calibration_queue:
                    position = round((server_time - when) * self.fs)
                    start = max(0, -position)
                    end = min(frames, len(tone) - position)
                    if end > start:
                        calibration.append((start, end, channels, tone[position + start:position + end]))
                    if position + frames < len(tone):
                        pending.append((when, channels, tone))
                self._calibration_queue = pending
            output_test = None
            testing = getattr(self, "_output_test", None)
            if testing is not None:
                channels, position = testing
                burst, test_peak, test_loudness = self._output_test_burst
                count = max(0, min(frames, len(burst) - position))
                output_test = (channels, burst[position:position + count], test_peak, test_loudness)
                self._output_test = (channels, position + count) if position + count < len(burst) else None
            chime_volume = self._vote_chime_volume
            chime_peak = self._vote_chime_peak
            chime_loudness_level = self._vote_chime_loudness
            synchronized = bool(getattr(self, "_sync_plans", []))
            room_plan = self._room_plan if synchronized else None
            if gapped:
                self._rearm_local_entry()
            if synchronized:
                sources, levels = self._synchronized_sources(frames, server_time)
            for path in ([] if synchronized else list(self.active_tracks.keys())):
                track = self.active_tracks[path]
                data = track["data"]
                if data.size == 0:
                    del self.active_tracks[path]
                    continue

                indices = (np.arange(track["ptr"], track["ptr"] + frames)) % len(data)
                chunk = data[indices, :]

                target = track["target_gain"]
                current = track["curr_gain"]
                if current != target:
                    if self.fade_samples <= 1:
                        ramp = np.full(frames, target, dtype=np.float32)
                        track["curr_gain"] = float(target)
                    else:
                        step = (target - current) / self.fade_samples
                        ramp_end = current + (step * frames)
                        ramp = np.linspace(current, ramp_end, frames)
                        if target > current:
                            ramp = np.minimum(ramp, target)
                        else:
                            ramp = np.maximum(ramp, target)
                        track["curr_gain"] = float(ramp[-1]) if frames > 0 else current
                else:
                    ramp = np.full(frames, current, dtype=np.float32)

                gained = (chunk * ramp[:, np.newaxis]).astype(np.float32)
                sources.append({
                    "signal": gained, "azimuth": track.get("azimuth"),
                    "reverb_send": self._reverb_send(track, frames),
                })
                if gained.size:
                    levels[path] = float(np.max(np.abs(gained)))

                track["ptr"] = (track["ptr"] + frames) % len(data)

                if track["curr_gain"] <= 0 and track["target_gain"] == 0:
                    del self.active_tracks[path]

            effects_enabled = self._program_effects_enabled
            off = getattr(self, "_off_channels", [])
            output_gain = 0.0 if self.muted else self.master_gain
            self.levels = {
                path: min(1.0, peak * output_gain) for path, peak in levels.items()
            }

        # Spatialise (positioned/decorrelated) + add the reverb return. These
        # objects are only ever touched here on the audio thread.
        if synchronized and server_time is not None and getattr(self.renderer, "rotation_deg_per_s", 0):
            self.renderer._angle = (
                (server_time - self._sync_plans[-1].epoch) * self.renderer.rotation_deg_per_s
            ) % 360.0
        dry, send = self._room_panner.render(
            sources, frames, room_plan, self.renderer, server_time=server_time,
        )
        wet = self.reverb.process(send, enabled=effects_enabled)
        mix = dry + wet
        if off:
            # Reverb, subwoofer bass and the room mix all stop here, so a
            # switched-off channel is silent whatever produced its signal.
            mix[:, off] = 0.0

        # Average the mix's own level before the chime joins it, so the
        # measurement never chases the acknowledgement it is levelling.  A
        # one-pole over block RMS follows the soundscape rather than its
        # transients, and it is the raw level: master gain scales the chime and
        # the mix together further down, so turning the room down keeps the
        # balance between them.
        live_channels = self.channels - len(off)
        if frames and live_channels:
            # Average over the channels that are on: silent ones would read as a
            # quieter room and turn the chime and test burst down with it.
            block_rms = float(np.sqrt(
                np.sum(np.square(mix), dtype=np.float64) / (frames * live_channels)
            ))
            coefficient = 1.0 - np.exp(-frames / (self.fs * VOTE_CHIME_RMS_SECONDS))
            self._mix_rms += coefficient * (block_rms - self._mix_rms)
        # The floor keeps a vote audible in a silent or sleeping room, where
        # scaling by the mix alone would acknowledge nothing at all.
        reference = max(self._mix_rms, VOTE_CHIME_RMS_FLOOR)
        if chime_loudness_level > 0.0 and chime_peak > 0.0:
            # Match loudness to loudness: the one-shot's per-channel short-term
            # RMS lands on `volume` of the way up to VOTE_CHIME_MAX_RATIO times
            # the mix's own level, so volume 0.25 sits level with the soundscape
            # and 1.0 is unmistakable over it.
            spread = np.sqrt(max(1, live_channels))
            target = chime_volume * VOTE_CHIME_MAX_RATIO * reference
            chime_gain = min(
                target * spread / chime_loudness_level,
                # One acknowledgement must not reach the clipper on its own,
                # however loud the mix it is being levelled against.
                VOTE_CHIME_OUTPUT_CEILING * spread / chime_peak,
            )
            mix += chime[:, np.newaxis] * (chime_gain / spread)
            if off:
                mix[:, off] = 0.0
        if output_test is not None:
            # Straight to the speaker's channels, bypassing the room map and
            # renderer: the point is to find where that physical output sits.
            # Added after the switch-off mask, so Test still finds what is
            # (or is not) attached to a channel that has been switched off.
            channels, samples, test_peak, test_loudness = output_test
            if len(samples) and test_loudness > 0.0 and test_peak > 0.0:
                test_gain = min(
                    OUTPUT_TEST_RMS_RATIO * reference / test_loudness,
                    OUTPUT_TEST_PEAK_CEILING / test_peak,
                ) / np.sqrt(len(channels))
                mix[:len(samples), channels] += samples[:, np.newaxis] * test_gain
        quiet = getattr(self, "_calibration_quiet", None)
        if quiet and server_time is not None:
            # Fade on the shared clock without stopping the receiver or its timeline.
            clock = server_time + getattr(self, "_calibration_delay_s", 0.0)
            if clock < quiet[1] and clock + frames / self.fs > quiet[0]:
                sample_time = clock + np.arange(frames) / self.fs
                silence = np.clip(np.minimum(sample_time - quiet[0], quiet[1] - sample_time) / 0.04, 0, 1)
                mix *= (1 - silence)[:, np.newaxis]
        for start, end, channels, tone in calibration:
            mix[start:end, channels] += tone[:, np.newaxis] / np.sqrt(len(channels))
        mix *= output_gain
        np.clip(mix, -1.0, 1.0, out=mix)
        outdata[:] = mix
