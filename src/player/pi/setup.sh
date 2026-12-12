#!/bin/bash
# Installs the CoSound receiver. Run by cosound-setup.service as root after
# the network is up; safe to re-run, and systemd retries it on failure.
set -euo pipefail
STAGE=/var/lib/cosound-setup
APP=/opt/cosound/player
VENV=/opt/cosound/venv
DONE=/var/lib/cosound/setup-done
say() { echo "cosound-setup: $*"; }

say "waiting for the network"
for _ in $(seq 1 60); do
    getent hosts deb.debian.org >/dev/null 2>&1 && break
    sleep 5
done

say "installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3-venv libportaudio2 alsa-utils avahi-daemon

python3 - <<'PY'
import sys
if sys.version_info < (3, 13):
    sys.exit(f"cosound-setup: the player needs Python 3.13+, found {sys.version.split()[0]}")
PY

id cosound-player >/dev/null 2>&1 || \
    useradd --system --user-group --home-dir /opt/cosound --shell /usr/sbin/nologin cosound-player
usermod -aG audio cosound-player

say "unpacking the player"
install -d -m 0755 /opt/cosound
rm -rf "$APP.new"
install -d -m 0700 "$APP.new"
tar -xzf "$STAGE/player.tar.gz" -C "$APP.new"
# Keep downloaded sounds and saved state from an earlier install.
if [ -d "$APP" ]; then
    for keep in assets conditioned vote_chimes cosound.json .config; do
        [ -e "$APP/$keep" ] && mv "$APP/$keep" "$APP.new/" || true
    done
    rm -rf "$APP"
fi
mv "$APP.new" "$APP"

say "installing Python packages (prebuilt wheels from the card)"
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --no-index --find-links "$APP/wheels" -r "$APP/requirements-pi.txt"
rm -rf "$APP/wheels"
chown -R cosound-player:cosound-player "$APP"

say "setting the 3.5 mm output level"
amixer -c Headphones sset PCM 0dB unmute >/dev/null 2>&1 || say "could not set the Headphones mixer level (continuing)"
alsactl store >/dev/null 2>&1 || true

systemctl daemon-reload
systemctl enable cosound-receiver.service
systemctl restart cosound-receiver.service
install -d -m 0755 "$(dirname "$DONE")"
touch "$DONE"
systemctl disable cosound-setup.service >/dev/null 2>&1 || true
rm -rf "$STAGE"

# Apply the Wi-Fi power-save setting from firstboot.sh: reconnect once, a few
# seconds after this unit finishes, so the install itself is never cut off.
wifi=$(nmcli -t -f NAME,DEVICE connection show --active 2>/dev/null | awk -F: '$2 == "wlan0" {print $1; exit}')
if [ -n "$wifi" ]; then
    systemctl reload NetworkManager || true
    systemd-run --quiet --on-active=5 --unit=cosound-wifi-reapply nmcli connection up "$wifi" || true
fi
say "done; cosound-receiver.service is running"
