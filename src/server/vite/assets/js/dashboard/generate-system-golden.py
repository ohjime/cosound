"""Regenerate from the repo root with the receiver's Python environment.

PYTHONPATH=src/player/src src/player/.venv/bin/python src/server/vite/assets/js/dashboard/generate-system-golden.py
"""

import json
from pathlib import Path

import numpy as np

from app.room import RoomGains, RoomSweep


def positions(motion):
    # RoomSweep squares the weight callback's output and interpolates power.
    # Use sqrt(XY) as a probe so that power is the renderer's actual XY sample.
    # Sample on its 60 Hz grid, including after a long-delayed join.
    sweep = RoomSweep.from_snapshot(motion, np.sqrt, {})
    samples = []
    for offset in (-1, 0, .25, 1, 1.25, 2.5, 3, 4.75, 5, 6.5, 10, 1234.75):
        at = motion["start_at"] + offset
        x, y = np.square(sweep.gains(at, 1, 48000)[0])
        samples.append([at, round(float(x), 10), round(float(y), 10)])
    return {"motion": motion, "samples": samples}


def drift():
    motion = {"mode": "shuffle", "seconds": 2, "start_at": 101.125, "seed": 3021009876}
    ids = ["room:3", "room:0", "room:2"]
    speakers = [{"id": f"room:{i}", "x": .5, "y": .5} for i in range(4)]
    speakers[0]["group"] = speakers[1]["group"] = "room:0"
    room = {
        "version": 1, "enabled": True, "speakers": speakers,
        "tracks": [{"sound_id": 1, "behavior": motion, "x": .5, "y": .5}],
    }
    sweep = RoomGains.from_snapshot(room, "room", 4).sweeps["1"]
    samples = []
    for offset in (-1, 0, .5, 1.75, 2, 513.875, 514.5):
        at = motion["start_at"] + offset
        a, b, c, d = sweep.gains(at, 1, 48000)[0]
        samples.append([at, float(d), float(np.hypot(a, b)), float(c)])
    return {"motion": motion, "ids": ids, "samples": samples}


if __name__ == "__main__":
    line = {"start": {"x": .25, "y": .8}, "end": {"x": 1, "y": 0}, "seconds": 2.5, "start_at": 101.125}
    loop = {
        "mode": "loop", "seconds": 5, "start_at": 1778818458.375,
        "points": [{"x": 0, "y": .5}, {"x": .1, "y": .5}, {"x": .1, "y": .5},
                   {"x": 1, "y": 1}, {"x": .3, "y": .1}],
    }
    data = {
        "positions": [positions(line), positions({**line, "mode": "pingpong"}), positions(loop)],
        "drift": drift(),
    }
    Path(__file__).with_name("system-golden.json").write_text(json.dumps(data, indent=2) + "\n")
