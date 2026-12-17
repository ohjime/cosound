"""Latest-only receiver diagnostics. Nothing here runs in the audio callback."""

import json
from pathlib import Path
from time import time
import tomllib


HEARTBEAT_SECONDS = 10
SAMPLE_SECONDS = 0.25
MAX_ITEMS = 128
MAX_BYTES = 8192

# The Pi bundle ships the source and pyproject.toml without package metadata.
try:
    with (Path(__file__).resolve().parents[2] / "pyproject.toml").open("rb") as project:
        SOFTWARE_VERSION = tomllib.load(project)["project"]["version"]
except (OSError, KeyError, ValueError):
    SOFTWARE_VERSION = "unknown"


class AssetProgress:
    """One writer (the refresh worker). Replace entries so old samples stay stable."""

    def __init__(self):
        self._assets = {}

    def begin(self, layers, manifest):
        self._assets = {
            str(layer["sound_id"]): {
                "sound_id": layer["sound_id"],
                "state": "ready" if str(layer["sound_id"]) in manifest else "downloading",
            }
            for layer in layers
        }

    def update(self, sound_ids, state, error=None):
        # Only fixed diagnostics reach the wire. Exceptions can contain URLs,
        # local paths, or authentication details.
        for key in sound_ids:
            item = self._assets.get(key)
            if item and item["state"] != "failed":
                asset = {"sound_id": item["sound_id"], "state": state}
                if error:
                    asset["error"] = error
                self._assets[key] = asset

    def snapshot(self):
        return list(self._assets.copy().values())[:MAX_ITEMS]


class StatusReporter:
    """Coalesce rapid changes, resending immediately on each new connection."""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.next_check = 0.0
        self._heartbeat = 0.0
        self._previous = None

    def poll(self, now):
        if now < self.next_check:
            return None
        self.next_check = now + SAMPLE_SECONDS
        state = self.snapshot()
        if state == self._previous and now < self._heartbeat:
            self.next_check = min(self.next_check, self._heartbeat)
            return None
        report = {
            "type": "player.receiver_status", "schema_version": 1,
            "software_version": SOFTWARE_VERSION, "sent_at": time(), **state,
        }
        # Preserve audible evidence even in an unusually large failed mix.
        # json.dumps defaults to ASCII, so character count equals wire bytes.
        wire = json.dumps(report, separators=(",", ":"))
        while len(wire) > MAX_BYTES and report["assets"]:
            report["assets"] = report["assets"][:len(report["assets"]) // 2]
            wire = json.dumps(report, separators=(",", ":"))
        self._previous = state
        self._heartbeat = now + HEARTBEAT_SECONDS
        return wire if len(wire) <= MAX_BYTES else None
