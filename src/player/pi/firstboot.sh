#!/bin/bash
# Runs once, as root, from cloud-init (runcmd) on the Pi's first boot.
# Offline steps only: move the token off the FAT boot partition, stage the
# payload, and hand the network-dependent install to cosound-setup.service,
# which retries until it succeeds. Never print the token.
set -euo pipefail
umask 077
BOOT=/boot/firmware/cosound
STAGE=/var/lib/cosound-setup

install -d -m 0755 /etc/cosound
if [ -s "$BOOT/token" ]; then
    { printf 'COSOUND_API_KEY='; tr -d '\r\n' < "$BOOT/token"; printf '\n'; } > /etc/cosound/player.env.new
    chown root:root /etc/cosound/player.env.new
    chmod 0600 /etc/cosound/player.env.new
    mv /etc/cosound/player.env.new /etc/cosound/player.env
fi
rm -f "$BOOT/token"

install -d -m 0700 "$STAGE"
cp "$BOOT/player.tar.gz" "$BOOT/setup.sh" "$STAGE/"
install -m 0644 "$BOOT/receiver.env" /etc/cosound/receiver.env
install -m 0644 "$BOOT/cosound-receiver.service" "$BOOT/cosound-setup.service" /etc/systemd/system/
rm -rf "$BOOT"
sync

# brcmfmac Wi-Fi power save makes the Pi miss connections other devices start
# (SSH, ping) while it is idle. setup.sh reconnects once so it applies now.
printf '%s\n' "[connection]" "wifi.powersave = 2" > /etc/NetworkManager/conf.d/99-cosound-wifi-powersave.conf
chmod 0644 /etc/NetworkManager/conf.d/99-cosound-wifi-powersave.conf

systemctl enable ssh || true
systemctl start ssh || true
systemctl daemon-reload
systemctl enable cosound-setup.service
systemctl start --no-block cosound-setup.service
echo "cosound firstboot: staged; cosound-setup.service is installing the receiver"
