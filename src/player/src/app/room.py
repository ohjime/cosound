"""Room coordinates to local output gains. All geometry runs off the audio thread."""

from dataclasses import dataclass, field
from hashlib import sha256
from math import dist, hypot, isfinite, sqrt

import numpy as np

from app.spatial import StreamFIR, make_lowpass_fir


def _point(node):
    xy = (node["x"], node["y"])
    if not all(type(v) in (float, int) and isfinite(v) and 0 <= v <= 1 for v in xy):
        raise ValueError("Invalid room coordinates")
    return xy


def off_channels(room, instance_id):
    """This device's channels an administrator switched off, sorted.

    Applies whether or not the room mix is enabled. A snapshot from a server
    without the setting has no list, which means every channel is on.
    """
    if room is None:
        return []
    if not isinstance(room, dict):
        raise ValueError("Invalid room layout")
    if room.get("version") != 1:
        return []
    outputs = room.get("off", [])
    if type(outputs) is not list or any(type(output) is not str for output in outputs):
        raise ValueError("Invalid list of switched-off outputs")
    prefix = f"{instance_id}:"
    return sorted({
        int(output[len(prefix):]) for output in outputs
        if output.startswith(prefix) and output[len(prefix):].isdigit()
    })


@dataclass(frozen=True)
class RoomSweep:
    start_at: float
    seconds: float
    power: np.ndarray

    cyclic: bool = False
    ease: bool = False

    @classmethod
    def from_snapshot(cls, node, weights, group_weights):
        at, seconds = node["start_at"], node["seconds"]
        if not all(type(v) in (float, int) and isfinite(v) for v in (at, seconds)) or not 1 <= seconds <= 60:
            raise ValueError("Invalid room motion timing")
        mode = node.get("mode", "sweep")
        if mode == "shuffle":
            seed = node["seed"]
            if type(seed) is not int or not 0 <= seed < 2**32:
                raise ValueError("Invalid speaker pattern seed")
            groups = sorted(group_weights)
            if not groups:
                return cls(at, seconds, np.square([weights((.5, .5))] * 2))
            # Each physical group has its own repeatable levels at every shared time knot.
            # Keep every group audible, and normalize across the whole room, not per client.
            knots = 257
            levels = np.array([
                [.2 + .8 * int.from_bytes(sha256(f"{seed}:{key}:{i}".encode()).digest()[:4], "big") / 2**32
                 for key in groups]
                for i in range(knots)
            ])
            power = np.square(levels)
            power /= power.sum(axis=1, keepdims=True)
            outputs = np.square([group_weights[key] for key in groups])
            local_power = (power @ outputs).astype(np.float32)
            return cls(at, seconds * knots, np.vstack([local_power, local_power[0]]), cyclic=True, ease=True)
        if mode == "loop":
            points = node["points"]
            if not isinstance(points, list) or not 3 <= len(points) <= 24:
                raise ValueError("Invalid loop points")
            vertices = np.array([_point(p) for p in points])
            vertices = np.vstack([vertices, vertices[0]])
        elif mode in ("sweep", "pingpong"):
            start, end = _point(node["start"]), _point(node["end"])
            vertices = np.array([start, end] if mode == "sweep" else [start, end, start])
            if mode == "pingpong":
                seconds *= 2
        else:
            raise ValueError("Unknown spatial behavior")
        # Sample at constant distance along the route, not at one speed per segment.
        distance = np.r_[0, np.cumsum(np.linalg.norm(np.diff(vertices, axis=0), axis=1))]
        steps = np.linspace(0, distance[-1], round(seconds * 60) + 1)
        points = np.column_stack([np.interp(steps, distance, vertices[:, axis]) for axis in (0, 1)])
        return cls(at, seconds, np.square([weights(point) for point in points]), mode != "sweep")

    def gains(self, server_time, frames, fs):
        steps = len(self.power) - 1
        phase = (server_time - self.start_at + np.arange(frames) / fs) * (steps / self.seconds)
        phase = np.maximum(phase, 0) % steps if self.cyclic else np.clip(phase, 0, steps)
        ix = np.minimum(phase.astype(int), steps - 1)
        frac = (phase - ix).astype(np.float32)[:, None]
        if self.ease:
            frac = frac * frac * (3 - 2 * frac)
        # Interpolating power, not gain, preserves total power across devices.
        return np.sqrt((1 - frac) * self.power[ix] + frac * self.power[ix + 1])


@dataclass(frozen=True)
class RoomGains:
    centre: np.ndarray
    tracks: dict[str, np.ndarray]
    sweeps: dict[str, RoomSweep] = field(default_factory=dict)

    @classmethod
    def from_snapshot(cls, room, instance_id, channels):
        if room is None:
            return None
        if not isinstance(room, dict):
            raise ValueError("Invalid room layout")
        if room.get("version") != 1 or room.get("enabled") is not True:
            return None

        # Channels grouped as one physical speaker count once in the room: the
        # speaker's share is split evenly in power across its channels.
        speakers = {}
        outputs = {}
        for speaker in room["speakers"]:
            group = speaker.get("group", speaker["id"])
            if type(group) is not str:
                raise ValueError("Invalid speaker group")
            speakers.setdefault(group, _point(speaker))
            outputs.setdefault(group, []).append(speaker["id"])
        local_ids = [f"{instance_id}:{channel}" for channel in range(channels)]

        def weights(point):
            distances = {key: dist(pos, point) for key, pos in speakers.items()}
            # An exact hit sends only to the coincident speakers. Scaling by the
            # minimum distance first keeps inverse-distance weights bounded.
            minimum = min(distances.values(), default=0.0)
            raw = {key: (minimum / d if d else 1.0) for key, d in distances.items()}
            norm = hypot(*raw.values()) or 1.0
            gains = {
                output: raw[key] / norm / sqrt(len(members))
                for key, members in outputs.items() for output in members
            }
            return np.array([gains.get(key, 0.0) for key in local_ids], dtype=np.float32)

        tracks = {str(track["sound_id"]): weights(_point(track)) for track in room["tracks"]}
        group_weights = {
            key: np.array([1 / sqrt(len(members)) if output in members else 0 for output in local_ids],
                          dtype=np.float32)
            for key, members in outputs.items()
        }
        sweeps = {}
        for track in room["tracks"]:
            behavior = track.get("behavior") or track.get("motion")
            if behavior is not None:
                sweeps[str(track["sound_id"])] = RoomSweep.from_snapshot(behavior, weights, group_weights)
        return cls(weights((0.5, 0.5)), tracks, sweeps)


class RoomPanner:
    """Audio-thread state for smooth room edits and switches to/from local routing."""

    def __init__(self, fs, layout):
        self.fs = fs
        self.channels = layout.channels
        self.fade_samples = max(1, round(fs * 0.08))
        self.blend = 0.0
        self.previous = None
        self.last_gains = {}
        self.subs = layout.lfe_channels
        self.sub_filter = StreamFIR(make_lowpass_fir(110, fs)) if self.subs else None

    def render(self, sources, frames, plan, renderer, *, server_time=None):
        if plan is None and self.blend == 0.0:
            return renderer.render(sources, frames)

        # On disable, keep the previous room field during the fade to the
        # device's original renderer. Reversing a switch starts mid-ramp.
        routing = plan if plan is not None else self.previous
        target_blend = float(plan is not None)
        steps = np.arange(1, frames + 1, dtype=np.float32) / self.fade_samples
        dry = np.zeros((frames, self.channels), dtype=np.float32)
        send = np.zeros(frames, dtype=np.float32)
        sub = np.zeros(frames, dtype=np.float32) if self.sub_filter is not None else None
        next_gains = {}
        for source in sources:
            sound_id = source.get("sound_id")
            target = routing.tracks.get(sound_id, routing.centre)
            current = self.last_gains.get(sound_id, target)
            sweep = routing.sweeps.get(sound_id)
            if sweep is not None and frames and server_time is not None:
                gains = sweep.gains(server_time, frames, self.fs)
                next_gains[sound_id] = gains[-1].copy()
            elif sweep is not None and server_time is None:
                gains = next_gains[sound_id] = current
            elif np.array_equal(current, target) or frames == 0:
                gains = target
                next_gains[sound_id] = target
            else:
                delta = target - current
                gains = current + np.sign(delta) * np.minimum(np.abs(delta), steps[:, None])
                next_gains[sound_id] = gains[-1].copy()
            signal = source["signal"]
            mono = signal[:, 0] if signal.shape[1] == 1 else signal.mean(axis=1)
            dry += mono[:, None] * gains
            # Local bass and diffuse return follow only the energy assigned to
            # this device. An exclusively remote source has zero local send.
            local_signal = mono * np.linalg.norm(gains, axis=-1)
            send += local_signal * source.get("reverb_send", 1.0)
            if sub is not None:
                sub += local_signal

        self.last_gains = next_gains
        if sub is not None:
            bass = self.sub_filter.process(sub)
            for channel in self.subs:
                dry[:, channel] += bass

        if self.blend != target_blend and frames:
            blend = self.blend + np.sign(target_blend - self.blend) * np.minimum(
                abs(target_blend - self.blend), steps
            )
            local, local_send = renderer.render(sources, frames)
            dry = local + blend[:, None] * (dry - local)
            send = local_send + blend * (send - local_send)
            self.blend = float(blend[-1])
        self.previous = routing if self.blend or plan is not None else None
        if self.previous is None:
            self.last_gains.clear()
        return dry, send
