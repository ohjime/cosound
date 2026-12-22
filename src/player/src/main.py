import gc
import os
import json
import argparse
import tempfile
from app.player import SoundDevicePlayer
from app.presence import speaker_presence
from app.client import (
    get_sound,
    get_latest_manifest,
)
from app.devices import detect_output
from app.conditioning import CONDITION_SAMPLE_RATE, condition_manifest
from app.utils import get_or_read_api_key, prompt_receiver_key, read_saved_api_key

ROOT_DIR = os.path.join(os.path.dirname(__file__), "..")
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")
CONDITIONED_DIR = os.path.join(ROOT_DIR, "conditioned")
CONFIG_PATH = os.path.join(ROOT_DIR, "cosound.json")


def list_output_devices() -> None:
    devices = SoundDevicePlayer.available_output_devices()
    print("Available output devices:")
    for index, device in devices:
        max_output = int(device.get("max_output_channels", 0))
        name = device.get("name", "Unknown")
        print(f"  [{index}] {name} (max_output_channels={max_output})")


def setup(api_key: str, target_fs: int):

    manifest = get_latest_manifest(api_key, startup=True)

    # Ensure the assets directory exists before reading from it
    os.makedirs(ASSETS_DIR, exist_ok=True)

    # Remove downloaded sounds not in Latest Manifest to save space (skip dirs)
    for sound in os.listdir(ASSETS_DIR):
        path = os.path.join(ASSETS_DIR, sound)
        if os.path.isfile(path) and sound not in manifest.keys():
            os.remove(path)

    # Download and save all sounds in Latest Manfiest
    for sound_id, remote_path in manifest.items():
        local_path = get_sound(sound_id, remote_path)
        # Update Manifest to point to Local Path
        manifest[sound_id] = local_path

    # Offline conditioning pass: decode/resample/loudness/loop-fix/de-harsh once
    # so even lossy sources play back cleanly. Manifest now points at the cache.
    print(f"Conditioning {len(manifest)} sound(s) @ {target_fs} Hz…")
    manifest = condition_manifest(manifest, CONDITIONED_DIR, target_fs, strict=True)

    save_config(api_key, manifest)
    return manifest


def save_config(api_key: str, manifest: dict) -> None:
    """Replace the saved credential only after successful setup, with private Unix permissions."""
    descriptor, path = tempfile.mkstemp(prefix=".cosound-", dir=os.path.dirname(CONFIG_PATH))
    try:
        with os.fdopen(descriptor, "w") as f:
            json.dump({"API_KEY": api_key, "MANIFEST": manifest}, f, indent=4)
        os.replace(path, CONFIG_PATH)
    finally:
        if os.path.exists(path):
            os.remove(path)


def main(
    token: str | None = None,
    master_gain: float = 0.7,
    channels: int = 0,
    output_device: str | None = None,
    headless: bool = False,
    on_demand_assets: bool = False,
    enroll: bool = False,
):
    if enroll and (headless or token):
        raise SystemExit("--enroll requires an interactive terminal and cannot be combined with --token.")
    api_key = prompt_receiver_key() if enroll else token or os.environ.get("COSOUND_API_KEY")
    if not api_key and headless:
        # There is nobody to answer a prompt; fail clearly so the service log says why.
        api_key = read_saved_api_key()
        if not api_key:
            raise SystemExit("No player token: set COSOUND_API_KEY (headless mode cannot prompt).")
    api_key = api_key or get_or_read_api_key()
    if len(api_key) != 43:
        print("Legacy player key: private sounds are unavailable. Enroll this receiver with --enroll.")

    # Probe the output; loops are conditioned at a shared rate, then adapted
    # to this device during loading without changing their canonical duration.
    device = detect_output(output_device)
    note = ""
    if device.channels_assumed:
        reported = int(device.raw.get("max_output_channels", 0))
        note = f" (assumed stereo; '{device.name}' advertises {reported}ch routing max)"
    print(f"Output: {device.name} — {device.channels}ch @ {device.samplerate} Hz{note}")

    if on_demand_assets:
        # The receiver refresh worker already fetches and conditions just the
        # missing current/previous layer IDs. Start it with no in-memory index.
        # Leave on-disk caches intact; cache hits are checked in that worker.
        print("Preparing audio on demand; skipping collection-wide preload.")
        manifest = {}
        if enroll:
            get_latest_manifest(api_key, startup=True)
            save_config(api_key, manifest)
    else:
        manifest = setup(api_key, CONDITION_SAMPLE_RATE)
    player = SoundDevicePlayer(
        channels=channels,
        master_gain=master_gain,
        device=output_device,
    )
    print(f"Speaker layout: {player.layout.describe()}")
    try:
        presence = speaker_presence(player.device_obj.name, player.layout)
    except (OSError, ValueError) as error:
        print(f"Could not identify room outputs: {error}. Set COSOUND_INSTANCE_ID to a stable UUID.")
        presence = None
    else:
        print(f"Room outputs: {presence['name']} ({presence['instance_id']})")
    # A full collection holds the GIL throughout, and it was measured at 28–45 ms,
    # longer than the audio thread can wait. Everything loaded so far lives for
    # the whole run, so move it out of the collector's reach.
    if headless:
        # Textual is never imported here: no event loop redraws, no terminal needed.
        from app.headless import run_headless

        gc.collect()
        gc.freeze()
        run_headless(api_key, manifest, player, presence)
        return

    from app.tui import CosoundPlayerApp

    app = CosoundPlayerApp(api_key=api_key, manifest=manifest, player=player, presence=presence)
    gc.collect()
    gc.freeze()
    app.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", default=None, help="Receiver API key")
    parser.add_argument("--enroll", action="store_true", help="Prompt for a new receiver key, replacing the saved key after authentication")
    parser.add_argument(
        "--master-gain",
        type=float,
        default=float(os.environ.get("COSOUND_MASTER_GAIN", "0.7")),
        help="Master output gain, 0.0 to 1.0 (default 0.7)",
    )
    parser.add_argument(
        "--channels",
        type=int,
        default=int(os.environ.get("COSOUND_OUTPUT_CHANNELS", "0")),
        help="Output channels. 0 means auto-detect (see devices.py).",
    )
    parser.add_argument(
        "--output-device",
        default=os.environ.get("COSOUND_OUTPUT_DEVICE"),
        help="Output device index or name substring. Default uses system default output.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        default=os.environ.get("COSOUND_HEADLESS", "").strip().lower() in ("1", "true", "yes"),
        help="Run without the TUI, logging to stdout (for systemd). Also COSOUND_HEADLESS=1.",
    )
    parser.add_argument(
        "--on-demand-assets",
        action="store_true",
        default=os.environ.get("COSOUND_ON_DEMAND_ASSETS", "").strip().lower() in ("1", "true", "yes"),
        help="Skip collection-wide preload; prepare sounds requested by playback.",
    )
    parser.add_argument(
        "--list-output-devices",
        action="store_true",
        help="Print output devices and exit.",
    )
    args = parser.parse_args()
    if args.list_output_devices:
        list_output_devices()
        raise SystemExit(0)
    main(
        token=args.token,
        master_gain=args.master_gain,
        channels=args.channels,
        output_device=args.output_device,
        headless=args.headless,
        on_demand_assets=args.on_demand_assets,
        enroll=args.enroll,
    )
