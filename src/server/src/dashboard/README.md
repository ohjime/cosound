# Operator dashboard interfaces

Enable `OPERATOR_DASHBOARD_ENABLED=1` in both the web and prediction processes.
The default is off. The site login is an HTMX modal. `dashboard:login` hosts
it and returns to a player by numeric ID. The dashboard never accepts a vote
key or authenticates a receiver.

## Adding a tab action

Use the matching `urls_<tab>.py`, `views_<tab>.py`,
`templates/dashboard/<tab>.html` and `vite/assets/js/dashboard/<tab>.js`.
Reverse routes with `player_id` under the `dashboard` namespace. The player
shell owns one store and one socket. The status template and `status.js` are
shared by all tabs for S6. PLAYING uses `c-explore-cosound-card`. The
`room-layers.js` store binds it to room commands without starting Web Audio.
The playing, voting and sleeping cards all use `c-core-mix-card` for
the artwork frame, description and dock. SYSTEM shows receiver reports.
LIBRARY saves through `dashboard:save-mix` so player-only layers survive
saving and loading.

- Put `@dashboard_required` outside the method decorator. The wrapper checks
  the flag, login and `can_operate`, and passes the authorized Player as the
  second argument. Keep CSRF protection on writes. Recheck the expected
  revision against locked state for commands.
- `render_tab(request, player, tab, **context)` serves a full page or just the
  HTMX panel. Each JS `mount<Tab>(panel, store)` can return a cleanup function.
  The shell calls it on tab replacement where a mount exists. Server-rendered tabs can use ordinary forms and HTMX without a JS mount. Discussion pagination is independent.
- Use `store.subscribe((snapshot, {connected, stale}) => ...)` for immediate
  and subsequent deliveries. Keep the returned unsubscribe function for cleanup.
  Treat snapshots as read-only. `await store.refresh()` reconciles after a
  command. The shell owns `start()` and `stop()`. See `store.js` for lifecycle.
- A dashboard connection indicates only that invalidations can arrive.
  Presence indicates a recent check-in. Only receiver reports can confirm audio.

## Algorithm and NFC

ALGORITHM displays the current room's validated program policy and playback
timing. It is independent of the existing manual/algorithm control command;
saving settings does not start playback or switch control modes. A signed
version detects concurrent changes, and the save rechecks the room manager
inside a transaction.

NFC is an operator-only asset generator. It uses the existing signed public
voting link, never a receiver authentication token. Preview/download requests
do not make a vote, activate the room, or alter its current mix.

## Snapshot and notifications

`build_player_state(player)` reads fresh data for an authorized player.
The shell and state GET pass `version=request.dashboard_version` because the
gate already read that counter before fetching the player. This order prevents
a snapshot from claiming a commit that occurred during its queries.

- `player` has `id`, `name` and optional `control_mode`, `control_hold_until`.
- `mix` is an ordered list of `sound_id`, `title`, `artist`, `artwork_url`,
  `tags`, `flavor`, `published`, `saved` (the manager’s favourite) and normalized
  `gain`. `sleeping` is separate. `playback_sync` contains the
  revision UUID, `effective_at` and `fade_seconds`.
- `room` follows the admin snapshot for `revision`, `enabled`, `tracks` and
  physical `speakers`. The speaker ID is the leader output ID. Channel numbers
  are zero-based. Grouped outputs share a position and report the latest
  linked member's `last_seen` (nullable). All numeric times including
  `server_time` are Unix seconds, except durations which are seconds.
- `version` orders invalidations for this player. Use the playback or layout
  revision for edit conflicts. `notify_dashboard(player_id, reason)` runs after
  commit. Use short constant reasons only. Existing player event publications
  already fan out. Additional producers such as receiver status can call it
  directly. The socket sends only `{type: "dashboard.changed", version, reason}`.

Redis holds one expiring integer per changed player. An atomic update takes
the greater of the previous value and Unix microseconds, then increments it.
Reads with a missing or unavailable key use the current clock. A transport
outage, clock change or eviction can lose ordering, so reconnects and 30 s
polls always reconcile from the database. The same version can have different
presence ages. `register_outputs` suppresses unchanged 25 s heartbeats before
fan-out. Joins, disconnects, expiry and reconnections still invalidate.
Polling also detects silence when no new registration arrives.

## Tests

Run `../.venv/bin/python main.py test --noinput dashboard` from `src/server/src`.
From `src/server/vite`, run `npm test` for all JS tests or
`node --test assets/js/dashboard/*.test.js` for the dashboard only.

## Manager sign-in gate (S4b)

The gate replaces the site modal described above. Only full HTML visits to
`dashboard:index` and `dashboard:player` can show it. Unauthorized tab,
discussion, JSON and action requests get 404. The socket continues to reject
non-operators before accepting a connection.

Reverse `dashboard:login` for the email and resend POSTs, and
`dashboard:verify` for the code POST. Supply the same optional numeric
`player_id` to both. The index omits it. Both forms support HTMX and ordinary
CSRF-protected POSTs. Success returns an HX-Redirect or HTTP redirect to the
original player or list. The old numeric `?next=` works on login GET only.

The session holds one pending `dashboard_login` challenge, separate from
the site modal. Both flows use the same cache limits and code helpers.
Unmatched addresses get the same form and attempt budget without a queued
email. Verification requires the original active user to still manage the
requested player (or at least one player for the list). The gate never
creates an account or asks a guest to sign out first.

For the opt-in browser test, build Vite, then run from `src/server/src`
with a local test database and preinstalled Chromium. Set
`PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` if Chromium is outside Playwright's
default version directory.

```sh
uv run --no-sync --with playwright python main.py test --noinput dashboard.browser_gate
```

The test serves ASGI and the built assets on 127.0.0.1, blocks external
browser requests and reads the code from the test database task queue.
It checks retries and authenticated state with HTMX and JavaScript disabled
in separate sessions. The HTMX run also checks the dashboard socket.

## S6 receiver status

A receiver with a stable presence ID requests `X-CoSound-Receiver-Status-Version: 1`
on the existing player socket. It sends reports only after the server advertises
`receiver_status_version: 1` in `player.ready`. This requires the dashboard flag.
Older servers can keep rejecting unknown messages. Older receivers keep their
existing handshake and send no reports.

The v1 message has type `player.receiver_status`, integer `schema_version` 1,
`instance_id` (UUID), `software_version`, applied `revision` (UUID or null),
`assets` (sound ID, state and optional short failure), `audible` (sound IDs)
and `sent_at` (Unix seconds). A receiver samples changes every 250 ms and sends
a heartbeat after 10 s without a change. Transient preparation steps can
coalesce. Each list has at most 128 entries. For oversized mixes the receiver
shortens the asset list first. The server enforces 8 KiB per frame, drops reports
above four per second per socket and coalesces changes per player for 500 ms
on each ASGI worker. Identical heartbeats only extend freshness.

`room.receivers` contains one entry per linked installation with `instance_id`,
`name`, `online`, `in_use`, `last_seen` and nullable `status`. A fresh report has
`verified`, `software_version`, `revision`, `assets`, `audible`, `received_at` and
`expires_at`. Presence and server receipt each expire after 90 s. The device's
clock cannot extend either deadline. A receiver credential binds on its first
valid presence or status. Legacy reports are marked unverified and cannot
replace a bound receiver's report. Revocation and legacy cutover hide reports.

PLAYING and SYSTEM count each installation with at least one enabled speaker
once, including offline receivers in the total. Confirmation requires a fresh
report of local signal on the scheduled revision. This describes the receiver's
rendered signal, without measuring the physical speaker. A ready asset can
still be pending. During transitions, assets describe the requested mix while
the applied revision and audible IDs can still describe the earlier mix.
Failed assets retry on the receiver's next refresh.

## SYSTEM room controls (S7)

The map reads the S4 store. Each new snapshot anchors the monotonic browser
clock to `server_time`. The marker starts at the first vertex until `start_at`,
then follows the saved path. Sweep holds its end, pingpong takes `seconds` each
way, and a loop takes `seconds` per closed lap. The display is computed, subject
to network delay. Drift shows the normalized spatial gain of each active
physical speaker before channel splitting. Reduced motion samples the map at
snapshot time and lets the operator step through a preview manually.

Speaker moves save on release. Arrow keys step 1% (Shift for 10%). Enter opens
the controls, with numeric positions measured from the top left. Moving a
track proposes a stationary position. Save path keeps a local draft. Only
Apply writes a track edit, using the revision from when the popup opened.
A 409 refreshes the map and requires review before retrying.

- `dashboard:system-layout` GET returns the admin room projection plus group
  IDs and active receiver credentials (name, display prefix, binding, affected
  assignments and confirmation digest). POST accepts a room-only `LayoutEdit`.
- `dashboard:system-speakers` accepts a `SpeakerEdit`. `dashboard:system-test`
  takes a speaker ID and revision. Success indicates a test request was sent.
- `dashboard:system-revoke` takes the receiver ID, revision and confirmation
  digest. The server rechecks the binding and assignments because a receiver
  can change channels without changing the layout revision.

Rebuild the golden fixture from the repository root with
`PYTHONPATH=src/player/src src/player/.venv/bin/python src/server/vite/assets/js/dashboard/generate-system-golden.py`.
The renderer supplies the coordinates on its 60 Hz sampling grid and the drift
levels. Run `npm test` and `npm run build` from `src/server/vite`. For the
opt-in Chromium smoke test, run
`uv run --offline --no-sync --with playwright python main.py test --noinput dashboard.browser_system`
from `src/server/src` with Playwright cached and Chromium or Google Chrome installed.
It uses a loopback-only Django test server and command-driven state refreshes.

## S5 · PLAYING controls

Apply migrations through `core.0033_player_muted` before starting the updated
web and prediction workers. The player snapshot adds `control_mode` (`algorithm` or `operator`),
`control_hold_until` (ISO timestamp or null), `muted`, `can_resume`,
`editing_empty`, `mix_transition_seconds` and `incoming_track_seconds` under
`player`. The current timeline can have a different fade.

Reverse each route as `dashboard:<name>` with `player_id`. POST JSON with
`X-CSRFToken` and an `expected` object copied from the snapshot at the start
of the edit. Use `playback_sync.revision` as `revision` and copy both player
control fields verbatim, including nulls. Include `can_resume: true` only while
a paused mix is available and `editing_empty: true` only after the last layer
was removed. The server checks these under the player lock. A
control change alone can leave the playback revision intact.

| Route name | Extra JSON fields |
| --- | --- |
| `take-control` | Optional positive integer `hold_seconds`. Omit or send null to hold indefinitely. |
| `return-to-algorithm` | None |
| `gain` | `sound_id`, numeric `gain` from 0 to 1 |
| `gains` | `gains` maps current sound IDs to gains from 0 to 1. Mute, isolate and volume steps each produce one revision. |
| `add`, `remove` | `sound_id` |
| `stop`, `resume` | None. Pause and restore the current mix. |
| `sleep`, `off` | None. Clear the mix, allowing listener wake-ups only for Sleep. |
| `wake` | None. Start a fresh algorithm mix, releasing an empty operator hold. |
| `mute` | Boolean `muted`. Keep mix selection, hold and layer gains intact. |
| `save-mix` | Optional `title` up to 255 characters |
| `load-mix` | `mix_id` of the user's SoundMix |

A successful response includes the new `expected` and a `saved_mix` of
`{id, title}` or null. Use `store.refresh()` to reconcile. HTTP 409 includes
a fresh snapshot under `state`. Discard the pending edits and let the operator
review before trying again. HTTP 400 includes an `error` and leaves the player
unchanged. The JS coalesces gain inputs over 250 ms and flushes on release.

Editing or saving under algorithm control starts a timed operator hold (S5b).
A timed hold normally hands back on the next prediction, including NFC
activation. Pause keeps the player awake and stores `paused` in the current
prediction. All receiver target gains go to zero. Layers, fader values and
the shared loop epoch stay intact. Edits, room unmute, algorithm switches,
listener taps and hold expiry cannot restart playback. Resume checks the
current sounds and rejoins the loops at their current position. It also
accepts a legacy pause stored in `stopped_mix`. Sleep and Turn off clear
the mix and pause state. Playback stays Scheduled until receivers confirm it.

In **Admin → Players → Player Program → Mix transition duration**, set the
gain and resume fade (default 8 seconds). Saving affects the next transition
without restarting the receiver. Any revision introducing a sound ID uses
1.5 times this setting (default 12 seconds, maximum 60). A simultaneous
replacement shares this crossfade. Zero keeps edits instant. Pause always
uses 3 seconds from the scheduled start, after the usual 2-second lead.
Fader changes during this ramp keep its original end time.

Sleep releases operator control. Turn off clears the mix and holds silence
indefinitely. It leaves the receiver computer running. Turn on and Wake
player both ask the configured policy for a fresh mix. If the room has no
active listeners or playable baseline, explicit wake can start a minimum-size
mix from published program tracks with audio. Public NFC activation keeps
its existing policy. Neither mode restores a paused mix. Use Resume for that.

Room mute persists across reloads and mix changes. It sends zero gains over
the existing receiver protocol and suppresses vote chimes. Unmute uses the
current fader settings. Like other mix changes it follows the scheduled
transition. Unmute before testing speakers in SYSTEM or admin.

On SYSTEM, Open voting page and Copy vote link use an independently signed public key.
Existing printed vote links remain valid. Rotating the player key invalidates
both formats. Preserve the Django signing key or configure a signing-key
fallback when rotating secrets for existing printed links.

PLAYING uses `core.eligibility.eligible_sounds(player)` for the picker and
rechecks eligibility at write time. This includes the program’s published
sounds and this player’s private uploads.
Only the creator's saved mixes of 1 to 8 distinct eligible sounds can load.
The algorithm still chooses at most five layers. When adding or loading
six to eight manually, the total loop duration must fit the same budget
as five maximum-length uploads. A missing duration counts as a full clip.
Saving uses the library's Cosound normalization
(gains round up in 0.05 steps) and never replaces another saved mix. The
venue uses only layer IDs and gains from a saved mix.

From `src/server/src` run
`../.venv/bin/python main.py test --noinput dashboard.test_playing core.test_operator_prediction`.
From `src/server/vite` run `node --test assets/js/dashboard/playing.test.js`.

For a local Playwright conflict check, open the same player as its manager in
two independent Chromium contexts. On a loopback DEBUG server, start with
50% gain. Pause the second context's gain POST at 49% using a route handler.
Set 51% in the first context and wait for HTTP 200, then continue the paused
request. Expect one HTTP 409, no retry, a visible conflict and 51% in both
contexts. Check the database revision changed and the epoch stayed fixed.

## S8 · Player library and card maker

LIBRARY lists the program's published public tracks and all sounds owned by
this player. Search matches title and artist. Filter by Program or Player
only. Mixes saves the current room mix and loads eligible saved mixes. Posts renders the current program's Post and read-only discussion.

New sound uses the Library card's local preview, waveform, loop check and
loudness controls. New audio must be mono or stereo at 8–96 kHz, up to
50 MiB. Trim longer recordings to `SOUND_MAX_SECONDS` (default 180) before
saving. The duration check uses decoded frame boundaries before folding the
seam. Optional artwork can be up to 10 MiB. Artist uploads still require
artwork. The operator can edit the title, artist credit, comma-separated
tags and story on the card. The credit defaults to the manager's display
name or selected sound creator. It creates no Artist and accepts no artist ID.

- POST multipart to `dashboard:library-create` with the NewSoundForm fields
  and `expected` as the same JSON object used by S5, encoded as a string.
  The default action `add` takes operator control through PLAYING. Use
  `action=save` to create only. Both recheck ownership and the revision
  under lock after the files are prepared. HTTP 201 returns `sound_id`,
  `added`, `card_url`, `sound` and `expected`. On a 409 review current state first.
  On an uncertain network result reopen LIBRARY before retrying.
- Newly stored audio and artwork have independent UUID keys. The shared bake
  streams FLAC into a temporary file. Provide disk space for uploads and
  output per concurrent request. Object storage cannot participate in the DB
  transaction, so cleanup of failed writes is best effort.
- `private_player` takes precedence over publication, artist ownership and
  collection membership. Private media never enters the algorithm's candidate
  pool. An operator hold can retain it on NFC activation. Player deletion is
  protected while private sounds exist. Removing a layer keeps the sound.
- Dashboard cards and state reference access-checked `library-media` routes.
  Require a private bucket with signed URLs and no public CDN aliases.
  Private S3 GETs expire in five minutes and bypass the public URL cache.
  Non-S3 test storage streams through Django. Keep MEDIA_ROOT private.
  The private manifest requires the dashboard flag and an individual receiver
  credential. A legacy credential doubles as a public NFC key and gets only
  the public library. Shared socket events for private changes invalidate
  instead of carrying the mix. A signed download is a bearer grant until
  expiry. Never log or share it.
- The receiver details on SYSTEM and the progress panel in LIBRARY use S6 reports. Creation confirms
  storage and scheduling only. Preparation failures retry at the receiver's
  next refresh. As with other S5 adds, a failed addition leaves existing
  available layers in place. A load can transition to a partial mix.

Run `../.venv/bin/python main.py test --noinput dashboard.test_library library.test_private_sounds core.test_bake_limits`
from `src/server/src`. For a mobile-width smoke test after building Vite, run
`uv run --offline --no-sync --with playwright python main.py test --noinput dashboard.browser_library`.
It uses a loopback-only HTTP server, generated audio and memory storage.
See [release checks](../../../../docs/operator-dashboard/RELEASE.md) for the
five-layer swap budget and cutover sequence.

## S9 · Media search

Apply `media_search.0001_initial` before serving either tab. In PLAYING or
LIBRARY, the sound and artwork buttons open **Upload file** or **Search
database**. Uploads work independently. Both search flags default off.
Set these variables on the server only and recreate the web processes.

- For sound search set `FREESOUND_ENABLED=1`, `FREESOUND_CLIENT_ID` and
  `FREESOUND_CLIENT_SECRET`. As a superuser open **Admin → Media search →
  Freesound connection**, register the displayed HTTPS callback in Freesound
  and connect the installation's account for original downloads.
  The database stores rotating OAuth tokens without application-level
  encryption. Protect backups and restrict access. Disconnect deletes the
  local grant. Revoke the account's authorization in Freesound as well.
- For artwork set `OPENVERSE_ENABLED=1`. Anonymous requests work with
  both Openverse credentials unset. To authenticate, set both
  `OPENVERSE_CLIENT_ID` and `OPENVERSE_CLIENT_SECRET`.
- The default allowlist accepts CC0 and CC BY plus Openverse public domain
  marks. `FREESOUND_ALLOW_NONCOMMERCIAL=1` permits NC material from either
  provider. `OPENVERSE_ALLOW_SHAREALIKE=1` permits SA artwork. Both default
  off. Before commercial use, review Freesound's API terms and filter
  **Admin → Media search → Media imports** by licence and provider.

The picker uses `dashboard:media-search`. POST to `dashboard:media-import`
with the S8 form and `freesound_id` or `openverse_id` in place of the
corresponding file. The server rechecks source metadata and licences,
validates the originals and writes source credits alongside the private
sound. Freesound previews can differ from the original. Trim and loop
editing require local audio. Search and import tests use mock providers.

## S5b · PLAYING timer and Manual control switch

This supersedes the S5 default for implicit takeovers. Set
`OPERATOR_HOLD_DEFAULT_MINUTES` in the web environment (default 120, minimum
1). Each edit, including Save mix and the shared add/load commands, gives
the operator at least that long from the time of the edit. A longer existing
hold keeps its end time. The explicit S5 `take-control` API still accepts
`hold_seconds` or an indefinite hold.

| PLAYING state | `player.algorithm_enabled` | `control_mode` | `control_hold_until` |
| --- | --- | --- | --- |
| Listeners steer the mix | true | algorithm | null |
| Operator until the displayed local time | true | operator | ISO timestamp |
| Algorithm off until switched on | false | operator | null |

The switch below the room name is on whenever the operator controls the
mix, including during timed holds. Switching it on starts indefinite manual
control. **Keep manual** removes the deadline from a timed hold. The predictor
checks expiry on its next cycle unless playback is paused.

Use the same CSRF header and `expected` as S5. POST
`dashboard:algorithm` with a JSON boolean `enabled` for the algorithm. Switching manual control off and
**Return now** (`dashboard:return-to-algorithm`) both clear the hold.
POST `dashboard:extend` with just `expected` to renew a timed
hold from now. This command returns 400 outside a timed hold. A stale
deadline alone causes a 409 even when the playback revision is unchanged.

## Mix description and controls

PLAYING uses a three-button dock for volume down, pause or play, and
volume up. SYSTEM holds room power, mute, timer actions, receiver status
and the voting links. LIBRARY holds saved mixes. The manual switch remains
under the player name, including when the room is asleep.

The first response supplies the active card's layers before the controls
load. A sleeping room uses the same card as Vote. **Wake up**
starts automatic selection in algorithmic mode or
opens a local empty layer in manual mode. A manual draft survives a tab
change while the playback revision matches. Choosing its first sound
wakes the room. Discarding it leaves the receiver untouched.

The plus button opens one local empty slot. Choose **Choose sound from
library** or **Create new sound**. Removing the last scheduled layer saves
an empty editor on the player for all managers until a new sound, Sleep,
Turn off or return to the algorithm. The receiver gets an empty layer list.
The blank slot has no sound ID and never enters the receiver schedule.

The sleeping card shows one question mark per minimum program layer.
An explicit wake on Vote or PLAYING starts the request immediately. The
overlay takes 260 ms to cover the sleeping card before either page
switches to the live card. PLAYING crossfades the frame over 600 ms
underneath. Once the request finishes and at least 880 ms have elapsed,
the veil fades out over 1,080 ms. The layer numbers appear once during
that fade. The fader pops in at center and slides to the current gain
without writing a level. Reduced motion keeps the status still and skips
the animations. Passive updates never trigger the status overlay.

Pause keeps the selected card visible and changes its transport to Resume.
Vote shows the sleeping card with a disabled **Paused** button until playback
resumes. Pausing never clears the active player layers.
The sleep caption reads **Sleeping Player** and **Mr. Sleepy Head**.
On Vote, a successful wake opens the current room layers
directly. The numbered buttons pop in individually and the dock grows
when more slots are needed. Seven numbers plus the add button still sit
on the left. Only the eighth layer centers the row. A wake does not
cast a vote.

While a sleeping room is under manual control, Vote explains that only
the manager can wake it and shows a disabled **Paused** button. The manager still sees
**Wake up** in PLAYING. Vote checks for a resumed mix or the end of the
hold while visible. A playing room under manual control still accepts
votes.

The carousel follows the current room continuously while visible, including
manual edits, using the signed `GET /vote/layers/` URL every five seconds
(backing off on failed reads). After a vote it refreshes without resetting
the cooldown. A new sound becomes selected; gain edits retain the selection.
Private sounds in this room's current mix show only their title and gain;
private artwork, files, credits, tags and library contents are not exposed.
The checks stop on navigation and pause while the tab is hidden. They
neither record another visit nor force the scheduler to change the mix.

Tab changes fade the old panel out. After two seconds a loader appears
and fades out before the new panel enters. An unsuccessful request keeps
the previous panel and its drafts available, with retry and sign-in or
full-page navigation as appropriate.

Mix description and Discussion share a Post. The manager reads it with
`GET /player/<id>/post/` and sends JSON with `version`, `action` and `post` to
the same URL. Preview renders Markdown with the voting page's renderer.
Save locks the post and checks the current manager and version again. A
stale edit returns 409. Posts shared with Explore or programs outside the
manager’s control are read-only. A post shared between several managed
rooms updates all of them. Composer, post identity, discussion and playback
are preserved. A publication date makes a post visible immediately, even
if set in the future. Removing it saves a draft.

Clicking the greeting, the article or **Edit Description** opens the
inline toolbar. Its heading changes from **Editing Description** to
**Unsaved Changes** until the changes are saved or undone. The inline
greeting uses the Post's existing 100-character field. Each
contributor has a pencil in edit mode. Apply changes the draft and Save
writes it with the rest of the post. ProseMirror loads separately from
the transport. The Markdown editor keeps tables, embeds and other
advanced content intact and previews it inline.
The browser warns before discarding a changed draft. Save writes the post
without taking over the mix.

After building Vite, run the Chromium tests from `src/server/src`
with `uv run --offline --no-sync --with playwright python main.py test --noinput dashboard.browser_playing dashboard.browser_post dashboard.browser_tabs`.
