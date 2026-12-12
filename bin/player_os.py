#!/usr/bin/env python3
"""make player-os: flash a microSD card as a headless CoSound receiver (Pi 3/4/5).

Run it in your own terminal (it asks for secrets and your Mac password):

    make player-os

It asks for the player token (twice, hidden), lets you pick a Wi-Fi network
this Mac knows (or type one) and its password (twice, hidden), downloads and
checks official Raspberry Pi OS Lite (64-bit), builds the player with
prebuilt Pi wheels, then erases the card you confirm by name, writes the
image, checks it, adds the first-boot setup and ejects the card.

The token and Wi-Fi password are kept in memory and written only to the card.
They are never passed as command arguments, logged or saved on this Mac. On the
first boot the Pi moves the token into /etc/cosound/player.env (root only) and
deletes it from the card. The Wi-Fi password stays in the card's network-config,
just as Raspberry Pi Imager leaves it.

Safety: only external, physical, removable disks of 4–256 GB are offered, the
card must be confirmed by typing its identifier, and it is re-identified right
before anything is written. The Mac's internal disk is never a candidate.
"""

import getpass
import hashlib
import io
import json
import lzma
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

HOSTNAME = "cosound-pi"
ADMIN_USER = "cosound"
OS_LIST_URL = "https://downloads.raspberrypi.com/os_list_imagingutility_v4.json"
OS_NAME = "Raspberry Pi OS Lite (64-bit)"
MIN_CARD, MAX_CARD = 4 * 10**9, 256 * 10**9
# Written last. Until the partition table is on the card macOS has nothing to
# auto-mount, and a mount (which writes to a FAT volume) can't spoil the check.
HEAD = 4 << 20
PI_PYTHON = "3.13"
PI_PLATFORMS = ["manylinux_2_39_aarch64", "manylinux_2_28_aarch64",
                "manylinux_2_17_aarch64", "manylinux2014_aarch64", "any"]

REPO = Path(__file__).resolve().parent.parent
PLAYER = REPO / "src" / "player"
PI_FILES = PLAYER / "pi"
CACHE = Path.home() / ".cache" / "cosound"
TOKEN_RE = re.compile(r"[A-Za-z0-9._~+/=-]{8,512}")


# --- terminal helpers ---------------------------------------------------------

def say(message=""):
    print(message, flush=True)


def step(message):
    say(f"\n\033[1m==> {message}\033[0m")


def fail(message):
    say(f"\n\033[31merror:\033[0m {message}")
    raise SystemExit(1)


def run(args, **kwargs):
    kwargs.setdefault("check", True)
    return subprocess.run(args, **kwargs)


def output(args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def ask(prompt, default=None):
    suffix = f" [{default}]" if default else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer or (default or "")


def ask_secret_twice(label, check=None, allow_empty=False):
    while True:
        first = getpass.getpass(f"{label} (hidden): ").strip()
        if not first and not allow_empty:
            say("  It can't be empty.")
            continue
        problem = check(first) if check else None
        if problem:
            say(f"  {problem}")
            continue
        if getpass.getpass(f"{label} again: ").strip() != first:
            say("  They didn't match. Try again.")
            continue
        return first


# --- questions ------------------------------------------------------------------

def token_problem(token):
    if not TOKEN_RE.fullmatch(token):
        return ("That doesn't look like a player token (expected 8+ characters of "
                "letters, digits or ._~+/=-). Try again.")
    return None


def wifi_interface():
    ports = output(["networksetup", "-listallhardwareports"]).splitlines()
    for i, line in enumerate(ports):
        if line.strip() in ("Hardware Port: Wi-Fi", "Hardware Port: AirPort"):
            return ports[i + 1].split(":", 1)[1].strip()
    return None


def saved_networks():
    interface = wifi_interface()
    if not interface:
        return []
    lines = output(["networksetup", "-listpreferredwirelessnetworks", interface]).splitlines()
    return [line.strip() for line in lines[1:] if line.strip()]


def choose_wifi():
    networks = saved_networks()
    shown = 15
    hidden = False
    while True:
        say("\nWi-Fi networks this Mac has joined (macOS hides names in live scans):")
        for number, name in enumerate(networks[:shown], 1):
            say(f"  {number:>2}. {name}")
        extra = "  a = show all, " if len(networks) > shown else "  "
        say(f"{extra}o = other (type a name)")
        choice = ask("Network").lower()
        if choice == "a":
            shown = len(networks)
            continue
        if choice == "o":
            ssid = ask("Network name (exact, case-sensitive)")
            hidden = ask("Is it a hidden network? y/N", "n").lower().startswith("y")
        elif choice.isdigit() and 1 <= int(choice) <= min(shown, len(networks)):
            ssid = networks[int(choice) - 1]
        else:
            say("  Pick a number, a or o.")
            continue
        if ssid and len(ssid.encode()) <= 32:
            break
        say("  A network name is 1–32 bytes.")

    def wifi_password_problem(password):
        if password and not (8 <= len(password) <= 63 or re.fullmatch(r"[0-9a-fA-F]{64}", password)):
            return "A WPA password is 8–63 characters. Try again."
        return None

    say(f"Password for \"{ssid}\" (leave empty only for an open network).")
    password = ask_secret_twice("Wi-Fi password", wifi_password_problem, allow_empty=True)
    region = ""
    try:
        region = output(["defaults", "read", "-g", "AppleLocale"]).strip().split("_")[-1][:2]
    except subprocess.CalledProcessError:
        pass
    while True:
        country = ask("Wi-Fi country code", region.upper() if len(region) == 2 else None).upper()
        if re.fullmatch(r"[A-Z]{2}", country):
            break
        say("  Two letters, e.g. CA, US, GB.")
    return ssid, password, hidden, country


def mac_timezone():
    try:
        target = os.readlink("/etc/localtime")
        return target.split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        return "Etc/UTC"


def ssh_public_key():
    for name in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"):
        path = Path.home() / ".ssh" / name
        if path.is_file():
            key = path.read_text().strip()
            if key:
                return path, key
    fail("No SSH public key in ~/.ssh. Create one with: ssh-keygen -t ed25519")


# --- the card -------------------------------------------------------------------

def disk_info(identifier):
    return plistlib.loads(subprocess.run(
        ["diskutil", "info", "-plist", identifier], check=True, capture_output=True).stdout)


def candidate_cards():
    listing = plistlib.loads(subprocess.run(
        ["diskutil", "list", "-plist", "external", "physical"], check=True, capture_output=True).stdout)
    root_disk = disk_info("/").get("ParentWholeDisk")
    cards = []
    for entry in listing.get("AllDisksAndPartitions", []):
        identifier = entry["DeviceIdentifier"]
        info = disk_info(identifier)
        size = info.get("TotalSize") or info.get("Size") or 0
        safe = (
            identifier != root_disk
            and info.get("Internal") is False
            and info.get("VirtualOrPhysical", "Physical") == "Physical"
            and (info.get("RemovableMedia") or info.get("Ejectable") or info.get("Removable"))
            and MIN_CARD <= size <= MAX_CARD
        )
        volumes = [p.get("VolumeName") or p.get("Content") or "?" for p in entry.get("Partitions", [])]
        cards.append((identifier, info, size, volumes, safe))
    return cards


def describe(identifier, info, size, volumes):
    return (f"/dev/{identifier}  {size / 1e9:.1f} GB  {info.get('MediaName', '?')}  "
            f"({info.get('BusProtocol', '?')}, external)  volumes: {', '.join(volumes) or 'none'}")


def choose_card():
    while True:
        cards = candidate_cards()
        safe = [c for c in cards if c[4]]
        for identifier, info, size, volumes, ok in cards:
            if not ok:
                say(f"  (skipping /dev/{identifier}: {size / 1e9:.1f} GB {info.get('MediaName', '?')} "
                    "is not an external removable 4–256 GB card)")
        if not safe:
            say("\nNo microSD card found. Insert it (a USB reader is fine) and press Enter, "
                "or Ctrl-C to stop.")
            input()
            continue
        say("\nCards that can be erased:")
        for identifier, info, size, volumes, _ in safe:
            say(f"  {describe(identifier, info, size, volumes)}")
        say("\n\033[1mEVERYTHING on the card you name will be erased.\033[0m")
        typed = ask("Type the card's identifier to erase it (e.g. disk6), or Enter to rescan")
        if not typed:
            continue
        typed = typed.removeprefix("/dev/")
        match = [c for c in safe if c[0] == typed]
        if match:
            identifier, info, size, _, _ = match[0]
            return identifier, size, info.get("MediaName")
        say(f"  {typed} is not one of the cards listed.")


def recheck_card(identifier, size, media):
    info = disk_info(identifier)
    now = info.get("TotalSize") or info.get("Size")
    if info.get("Internal") is not False or now != size or info.get("MediaName") != media:
        fail(f"/dev/{identifier} changed since you confirmed it. Nothing was written. Run again.")


# --- downloads ------------------------------------------------------------------

def fetch(url, dest):
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as response, open(tmp, "wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done, last = 0, 0.0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total and time.monotonic() - last > 0.5:
                last = time.monotonic()
                print(f"\r  {done / 1e6:,.0f} / {total / 1e6:,.0f} MB", end="", flush=True)
    if total:
        print(f"\r  {done / 1e6:,.0f} / {total / 1e6:,.0f} MB")
    tmp.replace(dest)


def sha256_of(path, start=0):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        while chunk := f.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest()


def first_partition_offset(image):
    with open(image, "rb") as f:
        mbr = f.read(512)
    if mbr[510:512] != b"\x55\xaa":
        fail("The image has no MBR partition table; refusing to write.")
    starts = []
    for i in range(4):
        entry = mbr[446 + 16 * i: 462 + 16 * i]
        start, count = struct.unpack("<II", entry[8:16])
        if count:
            starts.append(start * 512)
    if not starts:
        fail("The image has no partitions; refusing to write.")
    return min(starts)


def body_sha256(image, item):
    """SHA-256 of the image after HEAD, cached beside the checked image."""
    cached = image.with_name(f"{image.name}.body-{HEAD}.sha256")
    if cached.exists():
        expected, source = cached.read_text().split()
        if source == item["extract_sha256"]:
            return expected
    digest = sha256_of(image, HEAD)
    cached.write_text(f"{digest} {item['extract_sha256']}\n")
    return digest


def card_digest(identifier, skip_blocks, count_blocks, progress=True):
    reader = subprocess.Popen(
        ["sudo", "dd", f"if=/dev/r{identifier}", "bs=4m", f"skip={skip_blocks}",
         f"count={count_blocks}", *(["status=progress"] if progress else [])],
        stdout=subprocess.PIPE, stderr=None if progress else subprocess.DEVNULL)
    digest = hashlib.sha256()
    while chunk := reader.stdout.read(1 << 22):
        digest.update(chunk)
    return digest.hexdigest() if reader.wait() == 0 else None


def find_os():
    with urllib.request.urlopen(OS_LIST_URL, timeout=30) as response:
        listing = json.load(response)

    def walk(items):
        for item in items:
            yield from walk(item.get("subitems", [])) if "subitems" in item else [item]

    for item in walk(listing["os_list"]):
        if item.get("name") == OS_NAME and "pi3-64bit" in item.get("devices", []):
            if item.get("init_format") != "cloudinit-rpi":
                fail(f"{OS_NAME} now uses '{item.get('init_format')}' first-boot setup; "
                     "this tool writes cloud-init files. Update bin/player_os.py.")
            return item
    fail(f"Couldn't find {OS_NAME} in the Raspberry Pi OS list.")


def prepare_image():
    item = find_os()
    url = item["url"]
    folder = CACHE / "pi-os"
    folder.mkdir(parents=True, exist_ok=True)
    xz = folder / url.rsplit("/", 1)[1]
    img = xz.with_suffix("")
    checked = folder / (img.name + ".ok")
    say(f"  {item['name']}, released {item.get('release_date')}")
    if (img.exists() and checked.exists()
            and checked.read_text().strip() == item["extract_sha256"]
            and img.stat().st_size == item["extract_size"]):
        say(f"  Using the checked image in {img}")
        return img, item
    with urllib.request.urlopen(url + ".sha256", timeout=30) as response:
        expected_xz = response.read().decode().split()[0]
    if not xz.exists() or sha256_of(xz) != expected_xz:
        say(f"  Downloading {url}")
        fetch(url, xz)
        if sha256_of(xz) != expected_xz:
            xz.unlink()
            fail("The downloaded image failed its checksum. Run again.")
    say("  Download checksum OK; decompressing")
    with lzma.open(xz) as source, open(img, "wb") as out:
        shutil.copyfileobj(source, out, 1 << 22)
    if sha256_of(img) != item["extract_sha256"]:
        img.unlink()
        fail("The decompressed image failed its checksum. Run again.")
    checked.write_text(item["extract_sha256"])
    say("  Image checksum OK")
    return img, item


def prepare_wheels(workdir):
    """Download hash-checked Pi (aarch64, CPython 3.13) wheels for the locked deps."""
    exported = output(["uv", "export", "--frozen", "--no-dev", "--no-emit-project",
                       "--format", "requirements-txt", "--directory", str(PLAYER)])
    blocks = [b.strip() for b in re.split(r"\n(?=[A-Za-z0-9])", exported)
              if re.match(r"[A-Za-z0-9]", b)]
    key = hashlib.sha256(exported.encode()).hexdigest()[:16]
    wheels = CACHE / "pi-wheels" / key
    binary = [b for b in blocks if not b.startswith("wget==")]
    source = [b for b in blocks if b.startswith("wget==")]
    pins = [b.split(" ", 1)[0].split(";")[0].strip() for b in blocks]
    if not (wheels / ".ok").exists():
        say("  Downloading prebuilt Linux ARM64 wheels (hash-checked against uv.lock)")
        wheels.mkdir(parents=True, exist_ok=True)
        (workdir / "binary.txt").write_text("\n".join(binary) + "\n")
        platform_args = [arg for p in PI_PLATFORMS for arg in ("--platform", p)]
        run(["uvx", "--quiet", "pip", "download", "--quiet", "--dest", str(wheels),
             "--only-binary=:all:", "--python-version", PI_PYTHON, "--implementation", "cp",
             "--abi", "cp313", "--abi", "abi3", "--abi", "none", *platform_args,
             "-r", str(workdir / "binary.txt")])
        if source:
            (workdir / "source.txt").write_text("\n".join(source) + "\n")
            run(["uvx", "--quiet", "pip", "wheel", "--quiet", "--no-deps",
                 "--wheel-dir", str(wheels), "-r", str(workdir / "source.txt")])
        (wheels / ".ok").write_text("\n".join(pins))
    else:
        say("  Using cached Pi wheels")
    # Markers (e.g. colorama on Windows) are evaluated again on the Pi.
    requirements = "\n".join(b.split(" \\", 1)[0].strip() for b in blocks) + "\n"
    return wheels, requirements


def build_payload(workdir):
    wheels, requirements = prepare_wheels(workdir)
    files = output(["git", "-C", str(REPO), "ls-files", "--cached", "--others",
                    "--exclude-standard", "--", "src/player"]).splitlines()
    tarball = workdir / "player.tar.gz"
    with tarfile.open(tarball, "w:gz") as tar:
        for name in files:
            path = REPO / name
            if path.is_file() and "/.vscode/" not in name:
                tar.add(path, arcname=str(Path(name).relative_to("src/player")))
        for wheel in sorted(wheels.glob("*.whl")):
            tar.add(wheel, arcname=f"wheels/{wheel.name}")
        data = requirements.encode()
        info = tarfile.TarInfo("requirements-pi.txt")
        info.size = len(data)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(data))
    say(f"  Player bundle: {tarball.stat().st_size / 1e6:.0f} MB "
        f"({len(files)} files from src/player + {len(list(wheels.glob('*.whl')))} wheels)")
    return tarball


# --- first-boot configuration ---------------------------------------------------

def q(value):
    """A YAML double-quoted scalar (JSON strings are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def user_data(public_key, timezone):
    return f"""#cloud-config
# Written by `make player-os` (bin/player_os.py).
hostname: {HOSTNAME}
manage_etc_hosts: true
timezone: {q(timezone)}
apt:
  conf: |
    Acquire {{
      Check-Date "false";
    }};
users:
  - name: {ADMIN_USER}
    gecos: CoSound admin
    groups: [users, adm, sudo, audio, video]
    shell: /bin/bash
    lock_passwd: true
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    ssh_authorized_keys:
      - {q(public_key)}
ssh_pwauth: false
runcmd:
  - [bash, /boot/firmware/cosound/firstboot.sh]
"""


def network_config(ssid, password, hidden, country):
    point = f"        {q(ssid)}:\n"
    if password:
        point += f"          password: {q(password)}\n"
    if hidden:
        point += "          hidden: true\n"
    if point.count("\n") == 1:
        point = f"        {q(ssid)}: {{}}\n"
    return f"""# Written by `make player-os` (bin/player_os.py).
network:
  version: 2
  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: {q(country)}
      access-points:
{point}"""


def find_bootfs(identifier):
    part = f"{identifier}s1"
    for _ in range(30):
        try:
            mount = disk_info(part).get("MountPoint")
        except subprocess.CalledProcessError:
            mount = None
        if mount and (Path(mount) / "cmdline.txt").exists():
            return Path(mount)
        time.sleep(1)
        subprocess.run(["diskutil", "mount", part], capture_output=True)
    fail("The card's boot partition didn't mount. The image is written but not configured; "
         "run make player-os again.")


def configure_card(boot, token, ssid, password, hidden, country, public_key, timezone, tarball):
    cmdline = boot / "cmdline.txt"
    line = cmdline.read_text().strip()
    if "cfg80211.ieee80211_regdom=" not in line:
        line += f" cfg80211.ieee80211_regdom={country}"
    cmdline.write_text(line + "\n")
    (boot / "user-data").write_text(user_data(public_key, timezone))
    (boot / "network-config").write_text(network_config(ssid, password, hidden, country))
    (boot / "ssh").write_text("")
    folder = boot / "cosound"
    folder.mkdir(exist_ok=True)
    for name in ("firstboot.sh", "setup.sh", "cosound-receiver.service",
                 "cosound-setup.service", "receiver.env"):
        shutil.copyfile(PI_FILES / name, folder / name)
    shutil.copyfile(tarball, folder / "player.tar.gz")
    fd = os.open(folder / "token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    os.sync()


# --- main -----------------------------------------------------------------------

def main():
    if sys.platform != "darwin":
        fail("This tool runs on macOS.")
    if not sys.stdin.isatty():
        fail("Run this in a terminal: it asks for secrets with hidden prompts.")
    for tool in ("uv", "git"):
        if not shutil.which(tool):
            fail(f"'{tool}' is required.")
    key_path, public_key = ssh_public_key()

    say("\033[1mCoSound player OS\033[0m: makes a microSD card into a headless receiver")
    say(f"  hostname {HOSTNAME}, SSH as {ADMIN_USER}@{HOSTNAME}.local with {key_path}")

    step("Player token")
    say("Paste the room's player token. It is hidden, kept in memory and written only to the card.")
    token = ask_secret_twice("Player token", token_problem)

    step("Wi-Fi")
    ssid, password, hidden, country = choose_wifi()
    timezone = mac_timezone()

    step("Preparing Raspberry Pi OS and the player")
    workdir = Path(tempfile.mkdtemp(prefix="player-os-"))
    try:
        image, item = prepare_image()
        tarball = build_payload(workdir)

        step("Choose the card")
        identifier, size, media = choose_card()
        image_size = image.stat().st_size
        if image_size > size:
            fail("The card is smaller than the image.")
        if image_size % HEAD or first_partition_offset(image) < HEAD:
            fail("Unexpected image layout; refusing to write.")
        expected_body = body_sha256(image, item)
        blocks = image_size // HEAD

        step(f"Erasing and writing /dev/{identifier}")
        say("Your Mac password is needed to write to the card.")
        run(["sudo", "-v"])
        recheck_card(identifier, size, media)
        run(["diskutil", "unmountDisk", f"/dev/{identifier}"], stdout=subprocess.DEVNULL)
        recheck_card(identifier, size, media)
        say("  If macOS says the disk isn't readable, click Ignore (not Eject).")
        # Clear the partition table first so nothing on the card can be mounted.
        run(["sudo", "dd", "if=/dev/zero", f"of=/dev/r{identifier}", "bs=4m", "count=1"],
            stderr=subprocess.DEVNULL)
        run(["sudo", "dd", f"if={image}", f"of=/dev/r{identifier}", "bs=4m",
             "skip=1", "seek=1", "status=progress"])
        run(["sync"])

        step("Checking what was written")
        if card_digest(identifier, 1, blocks - 1) != expected_body:
            fail("The card doesn't match the image. It may be failing; try another card.")
        say("  Card matches the image")

        step("Writing the partition table")
        run(["sudo", "dd", f"if={image}", f"of=/dev/r{identifier}", "bs=4m", "count=1"],
            stderr=subprocess.DEVNULL)
        run(["sync"])
        with open(image, "rb") as f:
            expected_head = hashlib.sha256(f.read(HEAD)).hexdigest()
        if card_digest(identifier, 0, 1, progress=False) != expected_head:
            fail("The card's partition table didn't write correctly. Try another card.")
        say("  Partition table OK")

        step("Adding first-boot setup")
        run(["diskutil", "mountDisk", f"/dev/{identifier}"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, check=False)
        boot = find_bootfs(identifier)
        configure_card(boot, token, ssid, password, hidden, country, public_key, timezone, tarball)
        run(["diskutil", "eject", f"/dev/{identifier}"], stdout=subprocess.DEVNULL)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    say(f"""
\033[32mDone.\033[0m The card is ejected.

  1. Move it into the Pi, plug the 3.5 mm jack into the speaker's AUX input
     (speaker volume low), then power the Pi on.
  2. First boot takes about 5–10 minutes: it joins "{ssid}", installs the
     player and starts it. Then:
         ssh {ADMIN_USER}@{HOSTNAME}.local
         journalctl -u cosound-setup -u cosound-receiver -f
""")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        say("\nStopped. Nothing further was written.")
        raise SystemExit(130)
