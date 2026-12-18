# CoSound operator dashboard release checklist

This is a runbook for a future release. No step is authorized by this document.
Production baseline is `codex/pi-calibration-integration` at **`4a4590c`**.
Record the reviewed candidate SHA, test results, backup location, operator,
approvals and times. Keep credentials and signed media URLs out of this record.

## 1. Review the release and compatibility

- [ ] [Check the player tabs](PLAYER-TABS.md#how-to-check-a-release) after
  building and collecting static files. Confirm the highlighted tab matches
  the visible panel after both slow and rapid switches.

### Layer editor, pause and media search

- [ ] For an upgrade from `a5c0ef5`, back up the database and apply
  `media_search.0001_initial` even if both searches stay off. The library
  reads attribution from this table. Reversing it deletes the connection
  and import history. Keep the tables on a code rollback.
- [ ] Update web and prediction workers together. Verify that Pause stays
  awake, fades to zero over 3 seconds after the shared start and survives
  a scheduler tick. Verify a new track fades over 12 seconds at the default
  8-second room setting. The existing v1 receiver needs no update.
- [ ] Before reverting to older workers, explicitly sleep or turn off any
  paused rooms under operator supervision. Older code ignores the pause flag
  and could make the preserved layers audible.
- [ ] Leave `FREESOUND_ENABLED` and `OPENVERSE_ENABLED` off until configured.
  Follow [provider setup and licence controls](../../src/server/src/dashboard/README.md#s9--media-search).
  Confirm that provider outages still allow uploads. Check that the database,
  backups and admin callback logs protect credentials and grants.

### Base dashboard

- [ ] Run the [plan's suites and lexer check](PLAN.md#ground-rules-for-agents)
  on the combined candidate. Review receiver playback and before/after
  `make sync-stress` results. Use isolated services and synthetic media.
- [ ] Check the settings in `env/.env` and recreate web, worker and scheduler
  with the same values on changes. A restart can keep the old environment.

| Setting | Default | Effect |
| --- | --- | --- |
| `OPERATOR_DASHBOARD_ENABLED` | off | Gates dashboard HTTP, socket, status negotiation and private receiver media. Start dark. |
| `RECEIVER_LEGACY_TOKENS_ENABLED` | on | Accepts the public vote key for legacy receiver access. Disable after credential cutover. |
| `SOUND_MAX_SECONDS` | 180 | Maximum selected duration in seconds before folding the loop seam. Trim longer sources before saving. |
| `COSOUND_ON_DEMAND_ASSETS` (receiver) | off | Opt in to fetching only required assets instead of preloading the collection. |
| `COSOUND_BLOCK_CONDITIONING` (receiver) | off | Opt in to disk-backed conditioning. Whole loops still reside in RAM during playback. |

Login hardening, per-device authentication, public visibility filters and
new upload limits and keys take effect with the code. Each Player starts in
algorithm mode. Turning off the dashboard does **not** clear operator holds.

| Server | Receiver and credential | Result |
| --- | --- | --- |
| `4a4590c` | Old or new, legacy | Existing playback. No status. New receivers keep the local fade fix. |
| `4a4590c` | Either, per-device | Authentication fails. Upgrade the server first. |
| Candidate, dashboard off or on | Old, accepted legacy or valid per-device | Existing playback and presence. No status. Old local 15 s entry fade remains. |
| Candidate, dashboard off | New, accepted credential | Fade fix active. No status negotiation. |
| Candidate, dashboard on | New, valid per-device | Fade fix and verified v1 status with stable instance ID. Can fetch that player's private media. |
| Candidate, dashboard on | New, legacy enabled | Fade fix. Legacy reports are unverified. No private media. |
| Candidate | Either, revoked per-device or disabled legacy | HTTP and socket authentication fail. |

Private downloads require both the dashboard flag and per-device credentials
regardless of client version. Keep private tracks out of rooms that still
rely on legacy access. Require a private S3 bucket with signed GETs and
no public aliases. Test denial without a signature. Verify a fresh private
URL has a 300-second lifetime and a private, no-store response. Revocation
cannot erase a downloaded file or invalidate an existing S3 signature.
Test slow cold starts with a full catalog before trusting eager downloads
to finish within that window.
The v1 client requests `X-CoSound-Receiver-Status-Version: 1` and sends
`player.receiver_status` only after `player.ready` advertises
`receiver_status_version: 1`. Presence alone cannot confirm audio.

## 2. Pilot one non-production receiver

1. Use an isolated server, test player, test manager, local mail capture and
   private test storage. Check that the receiver's API and socket point only
   at that server. Start with low physical output. New Pi configurations use
   unity software gain. Preserve the original device settings and identity.
2. Verify the dark launch. Dashboard routes return 404 and the dashboard
   socket refuses access. Check existing public pages, admin, email and guest
   login, voting, predictions, receiver playback and a legacy reconnect.
   Check shared email and IP throttles, five failed attempts per code and
   the 10-minute expiry. Keep web port 8000 behind the trusted reverse proxy.
3. Follow [receiver provisioning](../receiver-credentials.md). Use the
   one-time secret via a protected prompt, never a URL, argument, log or
   fixture. Verify the bound UUID and presence for longer than 90 seconds.
   Enable the dashboard on this test stack and reconnect. Check v1 negotiation.
4. Sign in as the player manager. Confirm another account sees only the gate.
   In LIBRARY, preview and trim a new sound and use **Create & add to mix**.
   Check the private manifest, receiver preparation and the applied revision.
   Verify the audible report and listen at the speaker. Fast steps can
   coalesce. Check denial for another player, legacy keys and public pages.
5. Test a rejected upload and a failed download, then retry. An upload error
   must leave the previous mix intact. A receiver may play available layers
   while retrying missing ones on refresh. Check save, remove, reload,
   Stop/Resume, a stale edit (409), SYSTEM layout and speaker test. Vote
   during a hold, then return to algorithm control and verify a prediction.
6. Disconnect past the 90 s stale interval and reconnect. Test revocation
   on the isolated unit, including socket closure by the next 60 s recheck.
   Check a replacement credential, then disable legacy access on this stack.
   Verify that the printed vote link still works.

Check web memory and temporary disk during simultaneous card saves. Each
upload may need both its source file and a temporary FLAC. In the synthetic
180 s stereo test, peak traced Python allocations during baking were about
4.6 MiB for encoding and 1.1 MiB for copying. Measure full process RSS as
well because native codecs, concurrent requests and multipart transfers
add memory outside this test.

## 3. Gate Pi rollout on hardware evidence

Desktop results cannot qualify the Pi. Before any venue rollout, test on a
non-production **1 GB Pi** with its actual DAC, network, disk and intended
conditioning settings. Compare the same hardware and files before and after.

New audio inputs are limited to 50 MiB, mono or stereo, 8–96 kHz.
Artwork is limited to 10 MiB. The receiver conditions at 48 kHz and adapts to
the DAC. At 48 kHz, each second of float32 stereo requires
`48,000 × 2 × 4 = 384,000` bytes. Compression does not reduce this cost.

| Duration | One loop | Five layers | Five outgoing + five incoming |
| --- | ---: | ---: | ---: |
| 180 s | 65.9 MiB | 329.6 MiB | 659.2 MiB |
| 300 s (plan example) | 109.9 MiB | 549.3 MiB | 1,098.6 MiB |

The default cuts the example swap by 40%, leaving at most 365 MiB on a
nominal 1 GiB system for OS, reserved RAM, Python, DSP and temporary arrays.
A 96 kHz DAC doubles playback storage. Existing tracks are unchanged. Measure
the actual library's longest combinations and cold conditioning separately.
For a known safe ten-loop PCM budget in bytes, cap stereo seconds at
`floor(budget / (10 × DAC rate × 2 × 4))`. Lower the setting if necessary
and retest. The upload cap alone cannot guarantee a safe mixed catalog.

- [ ] Record peak RSS, minimum available RAM, swap activity, OOM events,
  disk space, throttling, underruns, callback misses and readiness times.
  Exercise the longest venue tracks and ten distinct maximum-duration stereo
  test files. Compare against the current library's measured peak. Run five
  layers with spatial processing and reverb, then swap
  all five for five others repeatedly, with both cold and warm caches.
- [ ] Test a manual eight-layer mix and a swap to eight different sounds.
  For six to eight layers the server limits new additions and loads to the
  combined duration of five maximum-length uploads, including muted tracks.
  At the default setting, eight loops averaging 112.5 seconds reach that
  limit. Check CPU load, memory and missed buffers on the Pi with effects
  enabled. The same total duration still leaves more simultaneous voices.
- [ ] On-time arrivals reach target at 0, 2, 8 and 30 s from `effective_at`.
  Check late starts, recovery after a device gap and wake-up for a local
  ramp from silence. Verify continued loop phase, actual output and reporting.
- [ ] Require stable memory after repeated swaps, no OOM, swap pressure,
  thermal throttling, missed buffers, audible gaps or timing regression.
  Investigate late preparation before approval. Record any opt-ins and
  recheck with [the Pi memory guide](../pi-player-memory.md).

## 4. Back up and deploy dark, only with owner approval

- [ ] Obtain **separate go-aheads** for any merge into the deploy branch
  and for production deployment. The repository is public. Push S2/S3 only
  together with the approved deployment. Confirm the reviewed branch tip,
  clean host checkout and ability to rebuild `4a4590c` before proceeding.
- [ ] Before deploying, verify the DB target, quiesce writes for the backup
  window and retain a protected PostgreSQL dump. From the host repository
  root, use a secure directory outside the checkout for `BACKUP_DIR`.
  Check each command's exit status. Test restore on isolated PostgreSQL 16
  with pgvector. Preserve media and configuration separately.

```sh
set -eu
umask 077
dump="${BACKUP_DIR:?}/cosound-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose -f docker/docker-compose.yml --project-directory . --env-file env/.env exec -T db sh -ec 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$dump"
test -s "$dump"
docker compose -f docker/docker-compose.yml --project-directory . --env-file env/.env exec -T db pg_restore --list < "$dump" > /dev/null
```

- [ ] Confirm the dashboard is off and legacy access is on. The approved
  deployment command from [PLAN.md](PLAN.md#baseline-and-release-posture) is

```sh
ssh -o RemoteCommand=none -o RequestTTY=no cosound 'cd /opt/cosound && make docker-deploy BRANCH=codex/operator-dashboard'
```

- [ ] Compose's `release` job runs `migrate --noinput`, `createcachetable`
  and `bootstrap_admin` before the new web, worker and scheduler start.
  Verify successful exit and applied migrations. After
  `core.0030_player_output_delays_ms`, Django may interleave two independent
  chains. Check the order within each chain.

| Chain | First | Then | Reversal loses |
| --- | --- | --- | --- |
| Receiver | `receivers.0001_initial` | `receivers.0002_receiver_status` | Latest reports, then credential hashes, bindings, revocations and legacy-use history |
| Core | `core.0031_player_control` | `core.0032_sound_private_player`, then `core.0033_player_muted` | Room mute, then sound ownership, holds, control mode and stopped mixes |

The update from `788ea61` needs only `0033`. Existing players start unmuted.
Before rolling back to a build without room mute, verify every muted room
can safely play or put it to sleep. Old readers send the stored fader gains.

All five migrations are schema-reversible. The `0032` reverse guard refuses
to drop ownership while private rows exist. Applying it leaves existing files
in place and existing sounds unassigned. It protects a player from deletion
while it owns sounds. New artist and operator uploads use unique keys for
audio and artwork. Reversing the migration does not rename any objects.

- [ ] Verify running SHA, migrations, worker email, scheduler, cache, Redis,
  asset loading, public site, voting, admin, old receiver connectivity and
  dark gate. Stop on errors or regressions. Monitor memory, temporary disk,
  HTTP errors, reconnects and playback through an operating cycle.
- [ ] Obtain owner go-ahead for **each** live receiver restart, upgrade or
  re-provisioning. Follow [the cutover inventory](../receiver-credentials.md#cutover),
  including offline units. With separate approval disable legacy access across
  all serving processes and recheck NFC voting and receiver authentication.
  While legacy access is on, anyone with an old token-based vote link can authenticate.
- [ ] Obtain go-ahead to enable the dashboard. This switch is global.
  Recheck gate, operator commands, private media access and acknowledgements.

## 5. Rollback

1. Obtain owner approval and stop further changes. Prefer the compatible
   server. For a planned disable, load a safe public mix, let it settle,
   **Return to algorithm** and verify normal prediction on affected players.
   Set `OPERATOR_DASHBOARD_ENABLED=0` and recreate serving processes.
   During emergency disable, inventory remaining holds for recovery.
   Private tracks drop out of HTTP snapshots and manifests on disable.
   Check for silence or partial mixes and confirm output at the venue.
2. Keep legacy access off after cutover if possible. Re-enabling it requires
   separate approval and reopens vote-key access. Before a full rollback to
   **`4a4590c`**, restore legacy receiver credentials securely and verify each
   affected installation while the compatible server still runs.
3. Back up again, stop dependent processes and inspect migration plans with
   the candidate code available. Old code ignores private ownership. **Never
   serve a database containing private uploads with the old build.** Restore
   the pre-deploy backup in isolation or prepare a reviewed sanitized copy
   excluding private rows and references, including saved mixes and timelines.
   Reconcile subsequent writes, media and receiver caches before switching.
4. Prefer retaining additive schema where safe. If explicitly approved, reverse
   on the sanitized database with the candidate image from `src/server`.
   Preview each command with `--plan`. Stop on unexpected dependencies.

```sh
python src/main.py migrate core 0031
python src/main.py migrate core 0030
python src/main.py migrate receivers 0001
python src/main.py migrate receivers zero
```

5. Reversal drops data and cannot recover it on reapply. A pre-deploy
   restore already has the old schema. Rebuild or restore the pinned
   `4a4590c` image and matching static assets and configuration. Verify the
   running SHA, database, public flows, predictions, old receiver playback
   and actual audio. Record data reconciliation and remaining security risks.
