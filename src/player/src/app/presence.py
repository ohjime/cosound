"""Identify positional outputs consistently across restarts and player upgrades."""

import os
from pathlib import Path
import socket
import tempfile
from uuid import UUID, uuid4, uuid5


def _installation_id():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "cosound"
    path = config / "installation-id"
    try:
        return UUID(path.read_text().strip())
    except FileNotFoundError:
        config.mkdir(parents=True, exist_ok=True)

    # Publish only a complete UUID, including when two new outputs start at once.
    with tempfile.NamedTemporaryFile(dir=config, mode="w", delete=False) as handle:
        handle.write(str(uuid4()))
    try:
        try:
            os.link(handle.name, path)
        except FileExistsError:
            pass
        return UUID(path.read_text().strip())
    finally:
        os.unlink(handle.name)


def speaker_presence(device_name, layout):
    explicit = os.environ.get("COSOUND_INSTANCE_ID")
    instance_id = UUID(explicit) if explicit else uuid5(_installation_id(), device_name)
    name = os.environ.get("COSOUND_SPEAKER_NAME") or f"{socket.gethostname()} · {device_name}"
    return {
        "instance_id": str(instance_id),
        "name": name.strip()[:80] or device_name[:80],
        "channels": [ch for ch in layout.positional if ch not in layout.lfe_channels],
    }
