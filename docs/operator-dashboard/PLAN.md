# CoSound operator dashboard — build plan

Revised 2026-12-17 after an audit of the deployed code. This file is the contract
for every agent working on `codex/operator-dashboard`. Read it in full before
starting a stage; your stage section says what you own.

## Goal

A real operator dashboard for a physical CoSound player at `cosound.ca/player/`
(URL generation must also work later at `player.cosound.ca`; no DNS changes now).
Tabs, in order: **SYSTEM | PLAYING | LIBRARY**, opening on PLAYING. It controls the
actual receivers, shows what they confirm, and never claims something is playing
because a server write succeeded.

## Baseline and release posture

- Production runs `codex/pi-calibration-integration` at `4a4590c` (deployed
  2026-12-12). This branch starts at `c086627` = `4a4590c` + "Default new Pi
  receivers to unity software gain". Every active feature branch is already in it.
- **The GitHub repository is public.** Commits that fix security weaknesses (S2,
  S3) are pushed only together with an approved deploy, never ahead of it.
- Nothing is merged into the deploy branch and nothing is deployed, and no live venue
  receiver is restarted or re-provisioned, without a separate go-ahead from the owner.
  When approved, this branch is deployed by name:
  `ssh -o RemoteCommand=none -o RequestTTY=no cosound 'cd /opt/cosound && make docker-deploy BRANCH=codex/operator-dashboard'`
  (there is no `make deploy`; `docker/deploy.sh` wraps the same target).
- New behavior ships dark: `OPERATOR_DASHBOARD_ENABLED` (env, default off in
  production) gates every new page, endpoint and socket. Existing public site,
  voting, admin and older receivers keep working with the flag off and on.

## Ground rules for agents

1. Work only inside the worktree you were given. Do not commit, push, merge,
   rebase, stash, reset, or create branches or worktrees: the lead reviews and
   commits. Leave your changes in the working tree.
2. Never ssh anywhere, never deploy, never contact `cosound.ca`, `api.cosound.ca`,
   S3 or any production service, never start a player/receiver against
   production, and never touch tmux sessions, other worktrees, `~/apps/cosound`,
   `~/.codex`, `~/.claude`, or Docker containers other than the test database
   and Redis named in your environment.
3. Never put a receiver token in a URL, browser code, logs or fixtures. Tests use
   generated fake tokens.
4. Follow `src/server/AGENTS.md` (template comment and single-line-tag rules) and
   run its lexer check after editing templates.
5. Reuse existing pieces (listed below) instead of building parallel models or UIs.
   Don't reformat or rewrite unrelated code.
6. Tests — the Makefile's "Running tests… All tests passed!" only echoes. Use:
   - server: `cd src/server/src && ../.venv/bin/python main.py test --noinput`
     (run from `src/server/src`, otherwise discovery finds 0 tests; run serially,
     because migration tests break under `--parallel`; labels such as
     `core.test_spatial_room` narrow it)
   - receiver: `cd src/player && PYTHONPATH=src uv run --with pytest python -m unittest discover -s tests`
     plus `PYTHONPATH=src uv run --with pytest pytest -q tests/test_conditioning_blocks.py tests/test_conditioning_memory.py`
   - frontend: `cd src/server/vite && npm test` (node:test) and `npm run build`
   - browser checks: Playwright with the preinstalled Chromium against a local
     `DEBUG=True` server on `127.0.0.1` only.
   Baseline on this branch: server 516 green (one stale runtime test was updated
   first; the 43 S3 URL tests need the fake AWS values the local `env/.env`
   provides), receiver 166 + 11 green, JS 238 green.
7. Your final message is a handoff of at most 500 words: files changed, what works,
   exact test commands and results, what you could not verify, risks, follow-ups.

## Vocabulary and existing pieces to reuse

- **Receiver**: the native player process, `src/player` (headless Pi units via
  `src/player/pi/`). There is no "MakePlayer" in the code.
- **Operator**: the signed-in user who manages the Player, i.e. `player.manager.user`
  (owner decision, 2026-12-17). Staff and superusers are not operators unless they are
  that user. No password is required; sign-in is by email code. Decided in exactly one
  helper, `dashboard.permissions.can_operate(user, player)`, so more operators per
  player can be added later by changing only that helper.
- **Card maker**: the Library new-sound card (`library.views.library_create_sound`,
  `library.forms.NewSoundForm`, `core.audio.bake_sound`, the `core_sound_*` Cotton
  components and `soundscape-store.js`). `card_demo` is the printable card
  designer and is not used here.
- Mix state: `Player.playing` (`Prediction` layers of `sound_id`/`sound_gain` 0–1),
  `Player.playback_sync` (revision, epoch, effective_at, fade_seconds),
  `Player.mix_transition_seconds`. Publishing: `core/player_events.py`,
  `core/player_signals.py`, `core/player_mix.py`, `app/consumers.py`.
- Room: `core/spatial_room.py` (`room_snapshot`, `apply_layout`, `edit_speakers`,
  `online_channels`), admin views in `core/admin.py` (room-layout, speakers, test,
  calibration) and `core/static/core/js/room_layout.js`. Presence every 25 s,
  stale after 90 s.
- Saved mixes: `library.models.SoundMix` → `core.models.Cosound`/`SoundLayer`.
- Discussion: `core/discussion.py`, `c-core-discussion`; one permanent comment per
  user per Post, paginated, not threaded.
- UI: Django + Cotton + HTMX 2 + Alpine + Tailwind 4 + DaisyUI 5 +
  `tailwindcss-motion` (Rombo). Home shell tabs: `app/templates/app/home.html`,
  `app_navigation_tabs.html`, `vite/assets/js/home-tab-motion.js`.

## Facts that shaped this plan

- The vote link `/vote/?player=<Player.token>` exposes the same secret that
  authenticates receivers (`app/api.py` `PlayerTokenAuth`, `/ws/player/`,
  `POST /spatial/presence`). All receivers of a player share that one token.
- The email login code is six digits from `random.choices`, with no expiry, attempt
  limit or rate limit.
- The predictor rewrites `Player.playing` on every cycle, sleeps the room after
  inactivity, and NFC "awaken" replaces any mix containing a sound outside
  `program.collection.published()`. Operator edits would be undone.
- The receiver multiplies every newly arriving track by a hard-coded 15 s local
  entry fade (`src/player/src/app/player.py` `LOCAL_ENTRY_FADE_SECONDS`), so
  configured transitions shorter than 15 s never take effect for incoming tracks.
- Receivers report only presence and clock pings. Nothing reports which revision
  or assets are prepared or audible. The server schedules every change for now+2 s.
- Layer gain (`sound_gain`) is applied before spatial panning; calibration is
  delay-only. A gain edit creates a new timeline revision (fades over
  `mix_transition_seconds`).
- There is no pause: sleeping is an empty mix; loops follow the shared epoch.
- Motion format: `sweep`/`pingpong` (start, end), `loop` (3–24 points, always
  closed), `shuffle` (speaker drift, no XY position), `stationary`, `inherit`;
  1–60 s per lap; room overrides beat program defaults; Apply is revision-checked.
- Playback holds whole loops as float32: five 5-minute stereo loops ≈ 549 MiB and a
  five-for-five swap briefly ≈ 1.07 GiB, more than a 1 GB Pi has.
- `bake_sound` runs inside the web request and keeps the whole FLAC in memory; the
  production droplet has ~96 MB available. Storage keys are `sounds/<upload stem>.flac`
  with django-storages overwrite on, so equal names overwrite each other.
- `Sound.published` is the only visibility switch and also gates playback (manifest,
  predictor, awaken). Media URLs are presigned S3 links valid for one hour.
- Browsers get no live updates today. The ASGI router has only the token-auth
  receiver socket, with no session auth or Origin validation. Session and CSRF
  cookies are host-only.
- Freesound's API is free only for non-commercial use (commercial use needs a
  licence); original downloads need OAuth2 and are limited to 30/min, 500/day.

## Stages

Each stage lists what it owns. Files outside your list may be read, and touched only
where the stage says so.

### S1 — Receiver fade fix (receiver only)
Owns `src/player/src/app/player.py` and new/changed receiver tests.
- On-time arrivals follow the server envelope alone, so a configured 0, 2, 8 or 30 s
  transition is what the incoming track does. Keep the local entry fade for late
  joins (server gain already above zero when the track first becomes audible),
  a process joining a running room, device recovery (`_rearm_local_entry`) and
  wake-up joins.
- Regression tests with entry fades left active (`settle=False`): on-time
  transitions at 0/2/8/30 s reach target gain at the configured completion; late
  joins and device gaps still ramp from silence. No server change.

### S2 — Login hardening (security hotfix)
Owns `src/server/src/login/**` (and a settings constant if needed).
- Codes from `secrets`, compared in constant time, expire after 10 minutes, at most
  5 wrong attempts per code (then a new code is required), and cross-session
  throttles by email and by client IP on both sending and verifying, using the
  configured Django cache. Keep the current UX copy where possible.
- Tests for expiry, attempt exhaustion, throttles, and that the happy path and
  anonymous login still work.

### S3 — Receiver credentials (security; server first, Pis later)
Owns a new app `src/server/src/receivers/`, auth in `app/api.py` and
`app/consumers.py`, receiver provisioning in `core/admin.py`, `docs/receiver-credentials.md`,
and receiver client changes only if strictly needed.
- `receivers.Receiver`: player, name, optional bound `instance_id`, token hash
  (store only a SHA-256 of a 32-byte random token plus a short display prefix),
  created/last-seen/revoked timestamps.
- `X-API-Key` accepts a per-receiver token (preferred) or, while
  `RECEIVER_LEGACY_TOKENS_ENABLED` (default on), the legacy `Player.token`.
  Count legacy use so cutover readiness is visible. Revoked tokens fail everywhere
  (REST, WebSocket at connect and on its periodic re-check).
- A receiver token binds to the first `instance_id` it presents; presence for a
  different `instance_id` is rejected.
- Vote links keep `?player=<Player.token>` so printed NFC tags keep working. After
  cutover `Player.token` is only a public vote key. The admin stops showing
  `Player.token` inside receiver commands; it provisions a receiver token instead
  and shows it once.
- `docs/receiver-credentials.md`: provisioning and a cutover runbook (re-provision
  each Pi, verify, then turn legacy tokens off). The runbook is executed only with
  the owner's go-ahead.

### S4 — Read-only operator dashboard
Owns a new app `src/server/src/dashboard/`, `config/asgi.py`, `config/urls.py`,
the dashboard flag in `config/settings.py`, notification fan-out in
`core/player_events.py`, and `src/server/vite/assets/js/dashboard/**`.
- `/player/` lists the players the user can operate and opens one;
  `/player/<id>/` renders the CoSound shell with SYSTEM | PLAYING | LIBRARY,
  PLAYING by default, tab partials over HTMX like Home. Flag off → 404.
  Visitors who are not the player's manager get the manager sign-in gate (S4b);
  JSON and socket endpoints answer 404 to them. Use `reverse()` everywhere so the
  same views can later be mounted at `player.cosound.ca` via
  `config/middleware.py`.
- PLAYING: the current mix as cards reusing the vote/core sound card components
  without voting controls, plus the program Post's discussion (read-only list).
  Label it **Scheduled** (server state) — receiver confirmation arrives in S6.
  Distinguish a sleeping/empty mix, stale data and offline receivers.
- SYSTEM (read-only): grid map with speakers (online/stale from presence),
  layer markers at their authored positions, and a receiver/group list.
- LIBRARY: stub.
- Live updates: `/ws/dashboard/players/<id>/` with session auth
  (`AuthMiddlewareStack`), explicit Origin allow-list (CSRF does not protect
  WebSockets), `can_operate` at connect and every 60 s, the flag, and no writes
  over the socket. Messages are versioned invalidations; the client fetches a JSON
  snapshot (`/player/<id>/state/`) on connect, on each newer version, and on
  reconnect (backoff). Cards reconcile by stable `sound_id` (add/remove/reorder)
  without re-rendering the discussion or losing focus/scroll. A stale indicator
  shows when updates stop.
- Interface contract for later stages (create these files): `dashboard/permissions.py`
  (`can_operate`, `operable_players`), `dashboard/state.py` (`build_player_state`
  returning a versioned dict), `dashboard/events.py` (`notify_dashboard(player_id, reason)`,
  after commit), `dashboard/urls.py` including `urls_playing.py`, `urls_system.py`,
  `urls_library.py` (one per tab, owned by later stages), and JS modules
  `dashboard/store.js` (snapshot/version/reconnect) plus one module per tab.
- Motion via `tailwindcss-motion` with `motion-reduce:` fallbacks; deliberate
  transitions only.
- Tests: page/state/socket permissions (anonymous, other manager, flag off),
  Origin rejection, cross-player isolation, an update after `Player.playing`
  changes through the admin save path, reconnect/resync logic in node tests, and a
  Playwright smoke with two browser sessions on a local server.

### S4b — Manager sign-in gate (after S2 and S4 are merged)
Owns the gate views/templates in `dashboard/` and shared helpers it needs in `login/`.
- `/player/<id>/` for anyone who is not signed in as that player's manager (anonymous,
  a guest voter, another account) shows, in the CoSound shell: "To manage this player,
  enter the email of the account that manages it." Do not show the manager's email.
- Submitting an email sends a code only when it matches the player's `manager.user`
  email (case-insensitive). The response and the next step (code entry) are identical
  either way: "If that email manages this player, we've sent a code." This flow never
  creates accounts.
- Verifying the code signs that user in (Django `login`, rotating the session) and
  opens the dashboard. Someone already signed in as another account sees which
  account they are using and can switch.
- `/player/` lists the players the signed-in user manages; with none, it offers the
  same email sign-in. Reuse S2's code generation, expiry, attempt limit and throttles
  through shared helpers; do not duplicate them.
- Tests: anonymous and non-manager visitors get the gate; a wrong email gets the same
  response with no email sent and no account created; the right email gets a code and
  verification opens the dashboard; throttles and expiry apply; guest accounts never
  operate; JSON/socket endpoints stay 404 for non-managers.

### S5 — Control mode and PLAYING controls (server only)
Owns `dashboard/urls_playing.py` + its views/templates/JS, predictor changes in
`core/predict.py` and `core/prediction/**`, and one `core` migration.
- `Player` control mode: `algorithm` | `operator`, with optional hold expiry. In
  operator mode the predictor and NFC awaken never rewrite the mix; votes are still
  recorded and chimes still play. "Return to algorithm" hands control back.
  Shown on PLAYING.
- Controls (CSRF, `can_operate`, JSON): per-track gain (0–1, debounced client
  writes), add from the player's eligible sounds, remove from the mix only,
  Stop/Resume (fade to silence and remember the mix; resume at the current loop
  phase), Save mix / Load mix via `SoundMix`/`Cosound`.
- Writes carry the expected revision; a stale revision returns 409 with a fresh
  snapshot so a second operator's change is never silently overwritten.
- Gain edits use `Player.playing` and therefore fade over `mix_transition_seconds`;
  document it in the UI copy.

### S5b — Operator timer and algorithm switch (owner request, 2026-12-17)
Owns the PLAYING control-mode UI, its commands in `dashboard/views_playing.py`, the
hold default setting, and their tests.
- An operator edit made while the algorithm is on takes control for a default
  period (`OPERATOR_HOLD_DEFAULT_MINUTES`, env, default 120). Each further edit
  extends the hold to at least now + that period. PLAYING shows when the algorithm
  resumes, with Extend and Return now.
- An **Algorithm** switch on PLAYING: off disables the algorithm for this player
  with no expiry (operator mode, no hold end) until it is switched back on; on hands
  control back. Edits made while it is off keep it off. A polished, accessible
  toggle (role=switch, keyboard, clear on/off copy, tailwindcss-motion with
  reduced-motion fallback).

### S6 — Receiver status protocol (receiver + server)
Owns receiver status code in `src/player/src/app/**` (not `player.py` gain math),
`receivers/` status model and handlers, and the dashboard status component.
- Receivers send `player.receiver_status` over the existing socket on change and as
  a heartbeat: `schema_version`, `instance_id`, applied `revision`, per-asset state
  (`downloading`, `conditioning`, `ready`, `failed` + short error), audible sound IDs.
  Bounded size and rate on the server. Old receivers simply send nothing.
- The server keeps the latest status per receiver and notifies dashboards. Status from
  a per-receiver credential is attributed; status over a legacy token is shown as
  unverified.
- PLAYING and SYSTEM show requested vs confirmed (n of m receivers), pending,
  offline and failed with a retry.
- Keep the existing timeline (late receivers join at the correct phase). Shared
  activation gated on readiness is out of scope for the first release.

### S7 — SYSTEM tab
Owns `dashboard/urls_system.py` + its views/templates/JS. Calls into
`core/spatial_room.py` (extend only compatibly).
- Operator endpoints wrapping `room_snapshot`/`apply_layout`/`edit_speakers`/test,
  with `can_operate`, CSRF and revision 409s.
- Map: speakers and groups (drag with live coordinates, keyboard/numeric entry,
  save on release through the revision-checked path), online/stale, and track
  markers computed from motion settings + start time + server clock, labelled as
  computed. Golden positions generated from the Python renderer must match the JS.
  Drift has no position: show per-speaker levels instead.
- Receiver/group popup: name, channels, Off/On, Test, group/ungroup, and revoke the
  receiver credential (S3) after a confirmation listing affected assignments.
- Track popup → **Draw path**: popup closes, the rest of the UI dims, a "Draw on map"
  overlay takes clicks/taps and drags; undo, preview, save, cancel; then return to
  the same track popup. Freehand input is simplified to ≤24 points and saved as a
  closed `loop`; two points become `sweep` or `pingpong`. Nothing changes on the
  receivers until save + apply.
- Tests: endpoint auth/CSRF/409, geometry and simplification in node tests,
  keyboard, reduced motion, and a check that a saved path changes the payload
  receivers render.

### S8 — Private library and card maker
Owns LIBRARY (`dashboard/urls_library.py` + views/templates/JS), one `core`
migration, and the eligibility filters it must change.
- Player-only sounds: a separate eligibility field (not `published`) enforced in the
  manifest, predictor, awaken, explore, vote, library picker/search, saved-mix
  serialization and admin lists. Private sounds never appear publicly or on another
  player; URLs for them are minted only for that player's operators and receivers.
- Reuse the card maker for upload, artwork (optional here), preview and trim.
  Operators need not be artists. New uploads get unique storage keys (fix the
  artist path too, without renaming existing objects). Bake with bounded memory
  (spool to disk) and enforce duration/size limits sized for a 1 GB Pi.
- "Create & add to mix" is the default: once processing succeeds, add it in operator
  mode and show per-receiver download/condition/ready from S6. Failure keeps the
  old audio and offers retry. Removing from the mix keeps the library item.
- LIBRARY: Sounds, Mixes, Posts for this player with search/filter and load/add.
- Tests: upload → trim → private card → appears in this player's manifest only;
  invalid files; another player's operator and receivers denied; public publishing,
  explore and voting unchanged. Then write the release checklist (below).

### S9 — Freesound and Openverse search
- CoSound is not a commercial user today (owner, 2026-12-17), so Freesound's free,
  non-commercial API terms apply. Keep it behind its own flag, keys server-side; a
  missing key, quota or outage never breaks uploads or playback.
- Freesound search + previews with the API key; imports of originals through OAuth2
  as documented. Openverse for artwork. Store source, creator, licence and
  attribution on every import; allow only licences that permit the intended use,
  editing and redistribution. CC0 and CC BY by default; NC licences only when an
  explicit setting allows them. Make it easy to list imports by licence, because if
  CoSound becomes commercial the API needs a Freesound licence and NC imports must
  be reviewed. Imports go through S8's private validation and storage path. Tests
  with mocked HTTP.

## Waves

1. S1, S2, S3, S4 in parallel (separate worktrees; only S3 adds migrations, in its
   own app).
2. S4b, S5, S6, S7 in parallel after S2 and S4 are merged (only S5 adds a `core`
   migration; S6 migrates `receivers`).
3. S8, then the release checklist.
4. S9.

## Release checklist (completed in S8)

Migrations and their order; web/receiver version compatibility (old receivers,
legacy tokens); pilot on one non-production receiver; memory and transition checks
on a 1 GB Pi (five layers and a five-for-five swap); rollback (previous SHA, flag
off, migration reversibility); `pg_dump` before deploy; the deploy command above.

## Receiver performance budget (owner, 2026-12-17)

Receivers ran well on 1 GB Raspberry Pis before this work and must keep doing so.
No Pi rollout happens during this build; receivers are exercised on computers, and
the Pi hardware test comes later. Every change under `src/player` must:
- add no allocation, I/O, lock or blocking call per audio buffer; per-track work in
  the callback stays O(1);
- add no meaningful resident memory (status reporting keeps small fixed-size state,
  never copies audio);
- keep network work off the audio thread and the refresh worker's critical path;
- be measured before and after with the existing harnesses (`make sync-stress`,
  the playback tests) and the numbers reported in the handoff.

## Open decisions for the owner

None blocking.

Decided (2026-12-17): "Resound" means Freesound; the operator is the player's
manager user, signed in by email code; CoSound is not commercial for Freesound's
terms today; Pis are tested later, with no rollout during this build.
