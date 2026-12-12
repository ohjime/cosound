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
