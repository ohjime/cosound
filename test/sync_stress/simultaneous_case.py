"""Drive mix changes from the common launch time on the benchmark's isolated server."""
import json
import os
from pathlib import Path
import subprocess
import time

from fixtures import seed, configure, change_mix


def run(args, count, tracks, room_count):
    root = Path(__file__).resolve().parents[2]
    rooms, sounds = seed(room_count)
    configure(rooms, sounds, tracks, False)
    cmd = [args.simultaneous_player_python, str(root / "test/sync_stress/receiver/simultaneous_start.py")]
    env = {**os.environ, "PYTHONPATH": str(root / "src/player/src")}
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) as probe:
        try:
            config = {"port": args.port, "receivers": count, "tokens": [token for _, token in rooms]}
            probe.stdin.write(json.dumps(config) + "\n")
            probe.stdin.flush()
            start = json.loads(probe.stdout.readline())["start"]
            rounds = []
            for offset, gain in ((15, 0.66), (46, 0.33), (77, 0.55)):
                time.sleep(max(0, start + offset - time.time()))
                issued, revisions = change_mix(rooms, gain)
                rounds.append({"requested": issued, "revisions": revisions})
            time.sleep(12)
            events, _ = probe.communicate("done\n", timeout=35)
            if probe.returncode:
                raise RuntimeError("Receiver fixture exited before writing the result")
        finally:
            if probe.poll() is None:
                probe.kill()
    result = {"start": start, "rooms": [pk for pk, _ in rooms], "rounds": rounds,
              "receivers": json.loads(events)}
    (Path(args.out) / "simultaneous-start.json").write_text(json.dumps(result, indent=2) + "\n")
