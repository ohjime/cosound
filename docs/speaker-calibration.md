# Speaker timing calibration pilot

Use the combined `codex/pi-calibration-integration` branch if you want one
revision for the website and both players. It includes the deployed voting UI
base, the Pi headless/Wi-Fi/memory work, and the room calibration feature.
`codex/pi-player-memory` is unchanged. Nothing is deployed by checking out
this branch.

Before the two-device acoustic test, apply the server's additive player-delay
migration, enable HTTPS for microphone access, and install the new player
version on both devices. Keep the Pi's on-demand and block conditioning flags.
The phone does not need to be a player or have a synchronized clock.

Open the player's Room Map, expand Calibrate speaker timing, and choose Mac
and Pi outputs on different receivers. Leave receivers awake and keep the mix
quiet; the test chirps overlay the mix. Place the microphone equidistant where
practical, grant permission, and press Measure. The audio stays in the browser.
CoSound plays four chirp pairs in both orders. If the measured residual
offset is stable enough, Apply delay saves a bounded correction per receiver
and its output identity. Press Measure again to verify the residual.
Physical tests should include a second measurement after ten minutes.
Groups on the same audio device share the correction; this is not pairwise
calibration for multiple channels on a single receiver.

If measurements fail, make the room quieter, confirm both players report
synchronized timing, and test with a supported browser. Do not save a
compensation for variable drift. This workflow is not yet acoustically
validated on a real Mac and Pi pair.

## Walk-up calibration

The room admin now guides the operator to one physical speaker at a time.
Choose one output per receiver; group multiple channels of one cabinet on the
room map. With the phone about 30 cm from each cabinet, test five chirps per
stop. Return to the first cabinet for one last five-chirp check. Keep the
browser open throughout: the phone uses one continuous audio clock, captures
only the test windows, and sends chirp arrival times, never audio. The walk
is capped at four minutes. If a stop fails, retry it before moving on.

Updated receivers duck their normal audio only around each scheduled test,
then automatically restore it without pausing the shared playback clock.
The server removes the playback schedule and existing corrections, averages
the central observations from at least four matching chirps, and uses the repeat at the first
cabinet to correct small phone-clock drift. It rejects inconsistent samples
and requires explicit Apply before updating receiver delays. Measured delays
are for the speakers' hardware paths at equal microphone distances, not
travel times to one seat. The browser, Pi and all participating players
should use this revision before running the walk.
