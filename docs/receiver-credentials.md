# CoSound receiver credentials

**Owner approval required before deployment, provisioning, Pi changes, cutover or rollback.**
Coordinate the security release with the owner before pushing to the public repository.
Do not restart a live receiver without approval for that unit and maintenance window.

## What changes

A Player keeps its existing `Player.token` and printed `/vote/?player=<Player.token>`
links. With `RECEIVER_LEGACY_TOKENS_ENABLED=True` (the default), anyone with that
link can still authenticate as a receiver. **The security cutover is complete only
when legacy access is off on every serving process.** Do not regenerate the vote
key during this rollout. Doing so breaks existing NFC links.

PLAYING, the program page and the admin NFC tools now generate signed
vote-only links. These cannot authenticate receivers. They remain valid
until the player key rotates or the signing key leaves both `SECRET_KEY`
and `SECRET_KEY_FALLBACKS`. Existing printed links still work as before.

Provision one `receivers.Receiver` per installation. The server generates 32
random bytes, encoded as 43 URL-safe characters without padding. It keeps the
SHA-256 hex digest, an eight-character display prefix, the Player, a name, a
nullable instance UUID, and creation, last-seen and revocation times. The
credential travels only in the `X-API-Key` header over HTTPS or WSS. Never put it
in a URL, JavaScript, shell argument, log, ticket, screenshot or source file.
Keep header and response-body logging disabled on these routes.

The four receiver routes are `GET /manifest`, `GET /cosound`, `GET /player` and
`POST /spatial/presence` on the API host (under `/api/` on the main site). The
socket is `/ws/player/`. The native client already sends this header. The
server exposes the Player as `request.auth` and the Receiver as `request.receiver`
(`None` for legacy), with `self.player` and `self.receiver` on the socket.
Response formats and per-Player throttle buckets stay the same.

The first successful presence report binds the credential to its `instance_id`.
Another UUID gets HTTP 403 because the key authenticates but cannot report for
that installation. No speaker changes are made. A legacy key can still report
multiple instances. The binding protects presence only. A stolen key could
still read the room or claim the same UUID, so revoke it immediately.

## Provision or replace a credential

1. In the admin, open **Players**, choose the room, save any pending edits and
   go to **Receivers**. This requires change permission on that Player.
2. Use a recognizable device name and choose **Provision receiver**. Copy the
   token from the one-time page directly to the intended device. Do not refresh
   or resubmit the form. If the token is lost, revoke it and issue another.
3. For an interactive remote player, run the displayed command in Bash from
   the repository root. Paste the token at its hidden prompt. The command
   supplies `COSOUND_API_KEY` through the environment and uses
   `COSOUND_ON_DEMAND_ASSETS=1` to skip the preloader's saved key. For a Pi,
   follow the procedure below. Clear the clipboard and close the one-time page.
4. Check the prefix, bound UUID and advancing **Last seen** on the Player page.
   For a planned replacement, revoke the superseded credential once verified.
   **Revoke** affects only that credential. New requests fail with HTTP 401 or
   socket close code 4401. Active sockets recheck on a room invalidation and at
   the next 60-second renewal even if the notification was missed. Revocation
   does not erase cached files, instantly silence a device or disable legacy access.

## Pi installation and re-provisioning

For a **new card**, use the existing `make player-os` workflow. This overwrites
the target card. At both hidden “Player token” prompts, supply this Pi's new
receiver token. Protect the card during staging. On first boot,
`src/player/pi/firstboot.sh` moves the secret off the boot partition into
`/etc/cosound/player.env`, removes the staged copy and starts
`cosound-setup.service`. The staged `src/player/pi/setup.sh` installs the player
and starts `cosound-receiver.service`.

For an **installed Pi**, keep the existing installation and speaker identity.
The service reads public settings from `/etc/cosound/receiver.env` (the template
is `src/player/pi/receiver.env`, installed mode 0644). **Never put the key in
that file.** It reads `COSOUND_API_KEY` from `/etc/cosound/player.env` as root.
There is no need to reflash the card or rerun setup.

1. Record the room, speaker assignments and expected UUID. Keep the output
   device name and `/opt/cosound/player/.config/cosound/installation-id` intact.
   They determine the UUID unless `COSOUND_INSTANCE_ID` is set. Preserve that
   override if present. For a planned hardware replacement, retire the old
   instance before reusing its UUID. Never clone an active identity.
2. At a private, unrecorded Pi console, replace the standard single-key file.
   The following prompts without echo, checks the new token format and
   atomically replaces the file as root with mode 0600.

   ```bash
   sudo bash -c '
     set +x
     set -eu
     umask 077
     read -rsp "Receiver token: " key
     echo
     [[ $key =~ ^[A-Za-z0-9_-]{43}$ ]] || exit 1
     tmp=$(mktemp /etc/cosound/player.env.XXXXXX)
     trap "rm -f -- \"$tmp\"" EXIT
     printf "COSOUND_API_KEY=%s\n" "$key" > "$tmp"
     unset key
     mv -- "$tmp" /etc/cosound/player.env
   '
   ```

3. Only after success, run `sudo systemctl restart cosound-receiver.service`
   and `sudo systemctl is-active cosound-receiver.service`. The unit sets
   `UMask=0077`. The default preload can also save the key in
   `/opt/cosound/player/cosound.json`. Protect that file and any older copies.
   Do not print the environment or configuration.
4. Verify the new prefix and UUID, then check the room map across several
   25-second heartbeats, including beyond the 90-second stale interval.
   Confirm channels, placement and actual audio at the venue. An active service
   or recent authentication alone does not establish successful playback.
   On HTTP 403, check the saved installation ID, device name and UUID. Correct
   the identity or revoke and re-provision. Do not edit a binding in place.

## Cutover

1. Inventory every active and intermittently connected installation. Back up
   PostgreSQL and record the previous release. Deploy the compatible server
   first with legacy access enabled. Apply `receivers.0001_initial` after
   `core.0030_player_output_delays_ms` via the normal release migration step.
   The migration adds two tables and leaves Player data unchanged.
2. Pilot one non-production unit, then re-provision and verify each installation
   individually. Include desktop players, spare devices and offline units.
   Keep a checklist by room, device, prefix, UUID and verification time.
3. Review **Last legacy use** for every Player. `LegacyTokenUse` records successful
   legacy authentication on HTTP, socket connection and periodic rechecks.
   Voting alone does not advance it. Observe at least a full operating cycle
   covering expected reconnects. Investigate new timestamps. A quiet interval
   alone cannot rule out a powered-off unit.
4. With owner approval, set `RECEIVER_LEGACY_TOKENS_ENABLED=False` in the
   server's `env/.env`. Recreate all serving processes with the updated
   environment using the approved release workflow. A plain container restart
   can retain the old environment.
5. Check **Legacy receiver access is disabled** in admin. Confirm a provisioned
   unit reconnects, updates presence and receives a new mix. Verify an existing
   NFC link opens the right room and an old credential fails HTTP and socket
   authentication. Use an isolated test Player for negative checks. Keep
   monitoring for missed installations.

## Rollback

- For an isolated failure, correct that unit's configuration or issue a
  replacement credential. Revoked credentials stay revoked.
- If cutover strands receivers, obtain owner approval to set the flag back to
  `True` and recreate all serving processes. **This restores receiver access
  to everyone with a legacy token-based vote link.** Monitor legacy use and schedule a new cutover.
  Existing per-device credentials continue working on the compatible server.
- A pre-S3 server understands only the old Player key. Before reverting the
  server release, restore legacy credentials on affected units through a
  protected console while compatibility is enabled and verify each one.
  The new-token validation above deliberately excludes the 64-hex legacy key.
  Prefer leaving the additive tables in place. If schema reversal is explicitly
  approved, back up first, stop dependent code, check migration dependencies
  and run `python src/main.py migrate receivers zero` from `src/server` with
  the S3 code available. This drops receiver credentials, bindings, revocations
  and usage history. Reapplying the migration alone cannot recover them.
