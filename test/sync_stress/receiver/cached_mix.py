"""Native plan installation for simulated, pre-cached receivers without a DAC."""
import json
import sys
import tempfile
import time
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

# Headless test process: avoid initializing PortAudio or probing host devices.
sys.modules["sounddevice"] = SimpleNamespace(OutputStream=Mock(return_value=Mock(time=0.0)),
                                            PortAudioError=RuntimeError)

from app.devices import OutputDevice
from app.player import SoundDevicePlayer, vote_chime_scale


def run(directory):
    config = json.loads(input())
    manifest = {}
    # Distinct paths preserve the real scheduler's identity for each loop.
    for sound in config["sounds"]:
        path = directory / f"{sound}.wav"
        sf.write(path, np.sin(np.arange(480) / 10) * 0.1, 48000)
        manifest[str(sound)] = str(path)
    device = OutputDevice(None, "Benchmark null output", 1, 48000, "Benchmark")
    with (patch("app.player.detect_output", return_value=device),
          patch("app.player.vote_chime_scale", lru_cache(maxsize=1)(vote_chime_scale))):
        players = [SoundDevicePlayer() for _ in range(config["count"])]

    installed = {}
    receipts = {}
    print("ready", flush=True)
    for line in sys.stdin:
        message = json.loads(line)
        receiver = message["receiver"]
        player = players[receiver]
        kind = message["kind"]
        if kind == "clock":
            player.clock.observe(*message["sample"])
        elif kind == "reset":
            player.clock.reset()
        else:
            info = message["info"]
            timeline = info["playback_sync"]
            revision = timeline["revision"]
            if not player._sync_plans or player._sync_plans[-1].revision != revision:
                skipped = player.schedule_cosound(manifest, info["layers"], timeline)
                if not skipped and player._sync_plans[-1].revision == revision:
                    installed[receiver] = (revision, timeline["effective_at"], kind)
        if receiver in installed and player.clock.ready:
            revision, deadline, source = installed[receiver]
            by_receiver = receipts.setdefault(revision, {})
            if receiver not in by_receiver:
                by_receiver[receiver] = [time.time(), deadline, source]
    print(json.dumps(receipts))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        run(Path(folder))
