# Synchronized players

Run the existing player command on each computer using the **same Player token**
and backend. Those instances share one soundscape timeline while each continues
to drive its own attached audio outputs. No new administrator setting or central
audio cable is required. Different Player tokens still represent independent
players, with their own predictions; sharing a server alone does not make their
mixes identical.

## Place speakers and layers in the room

Use the `feature/spatial-room-mix` branch on the server and each playback
computer. Start each player with its usual command and the same room token.
In production, the command is available under **Copy Remote Player Command**
on the Player's admin page.

1. Open **Admin → Players**, select the Player, and find **Room map**. The
   speaker list shows the computer, output device, and channel. A stereo
   device contributes two nodes. Dedicated subwoofer channels follow local
   bass routing. To give a computer a recognizable label, set
   `COSOUND_SPEAKER_NAME` before starting the player.
2. To find a speaker, press **Test** beside it in the list. Only that output
   channel plays four short bursts of noise, and its node pulses on the map.
   The burst sits about 10 dB above the soundscape's average channel level
   and follows the player's volume and mute. Test also selects the node, so
   the next click on the map places it. An interface can expose more channels
   than have speakers attached; Test shows which channels are actually wired.
   When two channels feed the same physical speaker, Shift-click (or
   Cmd/Ctrl-click) both rows and press **Group**. The grouped speaker is one
   node at the first channel's position, and Test plays its channels
   together. In the spatial mix it counts as one speaker, with its share
   split evenly in power across its channels. Grouping works for channels of
   the same computer and output device. Select a group and press **Ungroup**
   to split it again; its channels then start at the group's position.
   A channel with nothing attached still takes a share of the sound, which
   is lost. Press **Off** beside it: it leaves the map and plays nothing,
   with or without the spatial mix. The other channels share the sound
   between them instead, so the speakers you hear are not left quieter.
   Switched-off channels are listed under **Not in use**, where Test still
   sounds them and **Turn on** brings them back. Off applies to every
   channel of a grouped speaker. These speaker changes save immediately;
   unapplied moves stay in place to apply afterwards.
3. Place the speaker nodes where their physical speakers sit. Active layers
   start in the centre. Select a layer by name when several notes overlap,
   then drag it, click a destination, or position it with the arrow keys.
4. Turn on **Spatial mix** and click **Apply to players**. Each player ramps
   the layer's gain on its outputs while the loop keeps its shared phase.
   Placing a layer directly on a speaker sends its direct signal there.
   Equidistant speakers share it equally. The local reverb can still be heard
   on other channels of the same device.
5. Apply further edits while listening. To return to the device's usual mix,
   switch off **Spatial mix** and apply. The room remembers placements,
   including a sound that leaves the mix and later returns.

Players announce their outputs roughly every 25 seconds. After 90 seconds
without a heartbeat an output is shown as offline and omitted from the gain
calculation. Returning outputs recover their positions. Output identity
normally follows the local user's installation and device name. Set a unique,
stable `COSOUND_INSTANCE_ID` (UUID) when deployments clone user profiles or
when an output needs to retain its identity across device name changes.

The v1 room snapshot stores normalized 2D positions keyed by sound ID and
output ID. The player converts positions to constant-power inverse-distance
gains separately from its loop clock and mix envelopes.

### Set a playing layer’s spatial behavior

Use `feature/spatial-layer-motion` on the server and native clients and run the
Django migrations. In **Room map**, select a playing layer and place its marker
at the start. In **Spatial behavior**, choose **Sweep once**, pick the end on the
map (or enter its percentages), and set the duration. Press **Set behavior**,
turn on **Spatial mix**, and **Apply to players**. The layer sweeps once and
holds at the destination. Applying another sweep replays it.

Save to **Program default** for a reusable path in normalized room coordinates,
or **This room** for a local override. **Stationary** on the room disables any
program sweep for that layer; **Use program default** removes the override and
replays the inherited sweep if there is one. The map marker stays at the
authored start, not the current audible position. The Player–Program
relationship has not changed.

To audition, use **Test** to locate two independently addressable outputs,
place them at opposite sides of the map, and sweep one mono layer between
them over six seconds. Turn off program effects to hear just the direct path.
The native renderer uses a shared output timestamp, including for late joins;
the movement does not restart the source loop or alter the prediction. An
older native client ignores the motion and uses the static room positions.
A linked speaker group carrying a common feed does not test independent
routing. No physical speaker or acoustic synchronization test is implied.

Other options in the same editor:
- **Back and forth** repeats a straight path in both directions. The duration is for one leg.
- **Draw a loop** lets you click 3–24 waypoints on the map. It closes the route
  from the last point to the first, traveling at constant speed. Set seconds per lap.
- **Speaker drift** is not a moving point. Every online, enabled physical speaker
  group plays the layer at once. Each group's level glides between its own seeded
  targets. **Seconds between targets** sets the pace. The renderer keeps the
  total electrical power constant across the room; channels that feed one speaker
  share that speaker's level. Older saved “Speaker shuffle” settings now use this
  behavior automatically, with the same seed and interval.

The server sends behavior settings and a shared start time, not per-frame
positions. Each native client precomputes panning data and evaluates the same
phase from the output clock. Neither path loops nor the speaker pattern reset
source playback. Old clients keep static positions for the new behaviors.

## Adjust the reverb

Open the assigned **Player Program** in the admin and find **Audio effects**.
The default reverb applies to every sound unless that sound has a track
override. Set the default to **0%** for a dry starting point, then add reverb
to the individual sounds that need it. **100%** uses the player's original
reverb level. Saving the program updates connected players during playback.

To hear the entire room dry, open the **Player**, clear **Apply program audio
effects**, and save. The switch controls every playback computer using that
Player's token. Switch it back on to hear the saved program default and
overrides again. Speaker placement and direct track levels still apply in
both modes. These controls adjust reverb added during playback. Ambience
already in a recording is part of its direct sound.

## What BeatSync actually does

The reference studied is the supplied `beatsync-main` source tree. Paths below
are relative to its root; line numbers identify the inspected snapshot.

| Mechanism | BeatSync implementation |
| --- | --- |
| High-resolution time | `packages/shared/utils.ts:2` uses `performance.timeOrigin + performance.now()`, preserving an epoch reference while measuring elapsed time monotonically. |
| Four timestamps over WebSocket | `apps/server/src/routes/websocketHandlers.ts:164` timestamps receipt before parsing and timestamps the response immediately before sending. `apps/client/src/utils/ntp.ts:192` computes offset and round-trip delay. |
| Reject distorted timing probes | `apps/client/src/utils/ntp.ts:46` sends paired probes; `:126` compares client departure spacing with server arrival spacing. `packages/shared/constants.ts:6` sets a 25 ms gap, 5 ms tolerance, 16 retained measurements, 50 ms startup cadence, and 2.5 s steady cadence. |
| Prefer an uncongested measurement | `apps/client/src/utils/ntp.ts:166` selects the offset from the lowest-RTT measurement. `apps/client/src/store/global.tsx:1057` maintains the rolling window. |
| Prepare audio before scheduling | `apps/server/src/managers/RoomManager.ts:168` requests loading and waits for readiness, with a 3 s timeout defined at `:98`. Audio is downloaded and decoded locally; this is not an audio-streaming transport. |
| Publish a future deadline | `apps/server/src/managers/RoomManager.ts:284` broadcasts track, position, and server execution time. `:629` accounts for RTT and output compensation; `apps/server/src/config.ts:17` provides a 400 ms minimum scheduling lead. |
| Start on the audio clock | `apps/client/src/store/global.tsx:343` subtracts clock offset, output latency, and manual adjustment; `:881` captures an absolute audio deadline; `:1209` calls `AudioBufferSourceNode.start(deadline, trackOffset)`. |
| Join playback already underway | `apps/server/src/managers/RoomManager.ts:915` projects the track position forward to a future join deadline. |

The clock calculation is the standard four-timestamp construction. With client
send/receive times `t0`, `t3` and server receive/send times `t1`, `t2`:

```text
server_minus_client = ((t1 - t0) + (t2 - t3)) / 2
network_round_trip  = (t3 - t0) - (t2 - t1)
```

This removes measured server processing time. Choosing a low-RTT sample reduces
queueing contamination, but cannot identify a fixed difference between outbound
and inbound network delay. See the primary specification,
[RFC 5905, section 8](https://www.rfc-editor.org/rfc/rfc5905.html#section-8).

There are limits to what the reference implements. BeatSync refreshes its clock
estimate but does not continuously change an already-playing source's rate to
correct independent audio-hardware drift. Its
`apps/client/src/lib/audioContextManager.ts:341` output-clock mapping helper has
no callers in this snapshot. It also exposes manual timing adjustment and
ignores reported output latency above 100 ms
(`apps/client/src/store/global.tsx:328`). Its README's millisecond claim is not a
measurement of CoSound or a guarantee for arbitrary computers and speakers.

## CoSound's adaptation

The existing authenticated WebSocket carries small clock exchanges alongside
state notifications. The client maintains a monotonic local clock and selects
the lowest-RTT offset from a six-second measurement window, refreshed every two
seconds after a faster startup sequence. A capable receiver can prepare a
pushed mix directly from its cached sounds.
It also reconciles through the REST endpoint on join, reconnect, and periodic polls.

The server persists `Player.playback_sync`, containing a common playback epoch
and the gain-transition timeline. Changed mixes receive a shared transition
time two seconds ahead and a fade set by the Player’s **Mix transition duration (seconds)**.
The default is eight seconds. Edits apply to the next mix change. The previous gain envelope is
projected to the new transition time and those starting gains are retained, so
an update during a fade continues from the gain that the old timeline reaches
at the new transition. Connected instances retain their current envelope until
that boundary. All instances read the same timeline; starting a new process
does not reset the loops for players already running.

Each audio callback determines when its first output sample is expected to
reach the DAC, then reads the corresponding position in each loop. Fractional
phase correction keeps independent output clocks following the shared timeline.
Gain envelopes are evaluated against that same time, rather than against when
a WebSocket message arrived or a download completed. Downloads and conditioning
remain outside the audio callback. A late or reconnecting instance prepares the
assets and joins the current timeline. A newly started instance that receives a
still-pending transition waits for its boundary, rather than reconstructing the
superseded mix: up to the remaining two-second scheduling lead, in addition to
any time needed to acquire the clock and prepare assets. When the transition
is already underway, it joins at the current loop position and fade progress.

Asset conditioning uses a canonical 48 kHz rate before converting prepared
audio to the output device's rate. This keeps loop preparation consistent when
one device runs at 44.1 kHz and another at 48 kHz. Local spatial rendering,
reverb, channel routing, mute, and volume continue to operate on each machine.
If a newly requested asset cannot be prepared consistently, the existing mix
continues and a later refresh can retry; synchronized playback does not silently
substitute the unconditioned file. Unavailable previous-only assets do not block
joining a fully prepared target mix.

Vote confirmations also carry a shared playback deadline, half a second after
publication. Replicas choose the same note from the vote identifier. These
remain live notifications; votes missed while disconnected are not replayed.

The native timing primitive is `time.outputBufferDacTime`, the estimated DAC
time of the first sample of a callback buffer. It shares a stream clock with
`time.currentTime`; neither should be treated as a Unix timestamp. See
[PortAudio's callback time structure](https://files.portaudio.com/docs/v19-doxydocs/structPaStreamCallbackTimeInfo.html)
and [sounddevice's stream callback documentation](https://python-sounddevice.readthedocs.io/en/latest/api/streams.html#sounddevice.Stream).
The existing meter timer periodically samples `stream.time` between two local
monotonic readings, outside the audio callback. It caches their correspondence
and discards slow samples. The callback maps its DAC timestamp through that
cached correspondence, so a delay acquiring Python execution does not move the
audio deadline. No PortAudio API call is added inside the callback.

This is an architectural adaptation written for CoSound's native looping mixer,
not a port of BeatSync's TypeScript application. BeatSync is credited as the
reference for server-clock estimation, future scheduling, and late joins. Its
supplied `LICENSE` is MIT, copyright 2025 freeman-jiang. No BeatSync source files
or third-party runtime have been incorporated into the player.

## Deployment

Deploy the server change and apply its database migration for
`Player.playback_sync` before rolling out the updated players. Use the existing
server release/migration process; do not point new application workers at a
database that has not received the migration. All backend instances serving the
same players must use the same database and have synchronized host clocks.

After the server is ready, update the player software on each participating
computer and launch it with the existing command and the same Player token.
The normal WebSocket endpoint and authentication are reused. See
[live player updates](realtime.md) for the existing ASGI, proxy, and Redis setup.
No new port, multicast service, or administrator timing configuration is needed.
For a playback comparison, update every participating instance: an old client
cannot participate in the new timing behavior.

The existing REST quota (`PLAYER_API_RATE`, default `200/m`) is shared by all
receivers using one Player token. Clock probes use WebSocket and do not consume
it. Size that quota for large installations and fallback polling frequency:
11 receivers polling every five seconds already make 132 REST requests/minute,
before connection refreshes and manifest requests. The usual 30-second fallback
uses substantially fewer requests; changing this quota is a deployment capacity
choice, not a synchronization setting.

The two-second lead is preparation headroom, not a promise that every cold
download completes in two seconds. Slow clients can join later at the correct
phase. Persistent network loss, audio underruns, suspended computers, and
unreliable output timestamps can still disrupt synchronization. Extra delay
inside Bluetooth links, wireless speakers, or downstream DSP may not appear in
the audio driver's timestamps. Begin validation with wired outputs.

A new synchronized instance waits for its first clock estimate before sounding.
If the driver cannot provide output timing, the status reports **output timing
unavailable** and synchronized audio waits. An established clock continues in
holdover during a network interruption and is refreshed after reconnecting;
holdover accuracy degrades with oscillator drift. A legacy server without the
timeline still uses the existing local playback path.

## Protocol and automated checks

`player.ready` advertises `sync_version: 1`. The client then sends
`player.time_ping` with `schema_version: 1`, an integer `id`, and monotonic
`client_send` seconds. The server returns `player.time_pong` with those fields
and Unix `server_receive`/`server_send` seconds. The client records receipt
locally. Eight startup probes run 150 ms apart, followed by a two-second
heartbeat. Three valid observations establish the initial estimate.

`/api/player` adds `playback_sync` with `version`, `revision`, `epoch`,
`effective_at`, `fade_seconds`, and `previous_layers` (`sound_id`/`gain` pairs).
The existing `layers` array contains the target gains. Timestamps use Unix
seconds; the epoch stays fixed while revisions identify new gain envelopes.
A receiver sends the optional `X-CoSound-Mix-Version: 1` WebSocket handshake
header to accept `player.changed` frames containing a `mix` object. The object
contains the HTTP snapshot's playback timeline, target layers and program ID,
plus sleeping and activation state. The publisher reads the committed state
once per room. Receivers validate the timeline, retain newer installed
revisions, and use the same asset preparation and scheduling as HTTP updates.
Other room edits, unsupported or oversized payloads, and older clients use
the existing HTTP refresh. A save that includes both mix and metadata changes
also requests a metadata refresh. Audio files still use the manifest and cache.
Vote notifications additionally carry `play_at` in Unix seconds.

Run the player checks from `src/player`:

```sh
PYTHONPATH=src uv run python -m unittest discover -s tests
```

The new tests cover clock offsets and jitter, an hour of simulated clock drift,
late joins, scheduled transitions, device latency, output rates, loop duration
rounding, callback timing, reconnection, chimes, and failed preparation. Server
coverage includes persistent timelines, interrupted fades, atomic rollback,
migration backfill, token isolation, and clock-probe authentication. Run the
server timing subset from the repository root:

```sh
src/server/.venv/bin/python src/server/src/main.py test app.test_player_websocket core.test_playback_sync core.test_player_events --noinput
```

These checks simulate clocks and audio callbacks; they do not open speakers.

## Measure on real devices

No multi-computer acoustic measurements or measured millisecond results are
claimed yet. Automated clock and rendering tests cannot establish end-to-end
accuracy for a particular installation.

1. Start two or three updated computers with the same Player token and backend.
   Use wired outputs and a common test sound containing a short pulse or impulse
   at known intervals, with enough silence to distinguish successive pulses.
   Keep the master levels low enough to avoid clipping. Use the same selected
   output channel and comparable rendering settings when comparing waveforms.
2. Record an output from every computer **simultaneously into separate channels
   of one recording interface**. Separate recordings have separate clock errors
   and cannot prove synchronization. Suitable line-level capture measures the
   electrical outputs; microphones also include acoustic travel time and room
   reflections. Keep microphone distances equal or measure their difference.
3. Cross-correlate matching pulse windows between recorded channels. Convert the
   peak's sample lag to milliseconds using `1000 * lag / recording_sample_rate`.
   Save the lag over time, its spread, the largest deviation, and any dropouts.
   Check the waveforms so periodic pulses, reverb, or different spatial filters
   do not produce a misleading correlation peak.
4. Repeat while joining a third player after playback has started, changing the
   mix during a fade, and reconnecting one player after a network interruption.
   Verify that it joins the current loop position and fade rather than replaying
   the beginning. Test both warm caches and a first download.
5. Keep the capture running for at least an hour to reveal clock drift. Include
   devices with different sample rates, realistic CPU activity, and the actual
   deployment network. Record each device, driver, output path, sample rate,
   network topology, and software revision with the results.

Listening across speakers remains useful, but the simultaneous recording is the
evidence for a millisecond claim. An installation's acceptable offset must be
checked against its measured output and acoustic paths, not inferred from a
successful WebSocket connection.
