import os
from datetime import timedelta
from unittest.mock import patch

from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import formats
from django.utils import timezone

from app.api import get_cosound, get_player
from config.settings import _operator_hold_minutes
from core.eligibility import eligible_sounds
from core.models import (
    MAX_ALGORITHM_LAYERS, AlgorithmDecision, Cosound, Manager, PlaybackExposure,
    Player, Prediction, Sound, User,
)
from core.player_mix import player_mix
from core.predict import Algorithm
from library.models import SoundMix

from .views_playing import MAX_MANUAL_LAYERS


ACTIONS = (
    "algorithm", "extend", "take-control", "return-to-algorithm", "gain", "gains", "add", "remove",
    "stop", "resume", "wake", "sleep", "off", "mute", "save-mix", "load-mix",
)


class HoldSettingTests(SimpleTestCase):
    def test_hold_default_and_lower_bound(self):
        key = "OPERATOR_HOLD_DEFAULT_MINUTES"
        with patch.dict(os.environ):
            os.environ.pop(key, None)
            self.assertEqual(_operator_hold_minutes(), 120)
            for raw, minutes in (("0", 1), ("-5", 1), ("1", 1), ("45", 45), ("bad", 120)):
                with self.subTest(raw=raw):
                    os.environ[key] = raw
                    self.assertEqual(_operator_hold_minutes(), minutes)


@override_settings(OPERATOR_DASHBOARD_ENABLED=True, STORAGES={
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}, MEDIA_URL="/media/")
class PlayingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="operator", email="manager@example.org")
        cls.other = User.objects.create_user(
            username="other", email="other@example.org", is_staff=True, is_superuser=True,
        )
        cls.sounds = [
            Sound.objects.create(title=f"Loop {i}", embeddings=[0] * 5, published=True, duration=30)
            for i in range(MAX_MANUAL_LAYERS + 1)
        ]
        cls.outside = Sound.objects.create(title="Outside", embeddings=[0] * 5, published=True)
        cls.draft = Sound.objects.create(title="Unpublished loop", embeddings=[0] * 5)
        cls.first, cls.second = cls.sounds[:2]
        prediction = Prediction.new()
        prediction.add_layer(cls.first.pk, .63)
        cls.player = Player.objects.create(
            name="Hall", manager=Manager.objects.create(name="Venue", user=cls.user),
            playing=prediction, mix_transition_seconds=2,
        )
        cls.player.program.collection.add(*cls.sounds, cls.draft)
        cls.urls = {
            name: reverse(f"dashboard:{name}", kwargs={"player_id": cls.player.pk})
            for name in (*ACTIONS, "playing", "state", "library")
        }

    def setUp(self):
        self.client.force_login(self.user)
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=1))
        self.enterContext(patch("dashboard.state.dashboard_version", return_value=2))
        self.expected = self.precondition(self.state())

    def state(self):
        return self.client.get(self.urls["state"]).json()

    def precondition(self, state):
        return {
            "revision": state["playback_sync"]["revision"],
            **({"can_resume": True} if state["player"]["can_resume"] else {}),
            **({"editing_empty": True} if state["player"]["editing_empty"] else {}),
            "control_mode": state["player"]["control_mode"],
            "control_hold_until": state["player"]["control_hold_until"],
        }

    def post(self, action, status=200, **data):
        mode = self.player.control_mode
        response = self.client.post(
            self.urls[action], {"expected": self.expected, **data}, content_type="application/json",
        )
        self.assertEqual(response.status_code, status, response.content[:300])
        self.player.refresh_from_db()
        if status == 200:
            self.expected = response.json()["expected"]
            self.assertEqual(self.expected["revision"], self.player.playback_sync["revision"])
            automatic = action in ("wake", "sleep", "return-to-algorithm") or (action == "algorithm" and data["enabled"])
            if action == "mute":
                self.assertEqual(self.player.control_mode, mode)
            else:
                self.assertEqual(self.player.control_mode, "algorithm" if automatic else "operator")
        return response.json()

    def mix(self, title, sounds, creator=None):
        return SoundMix.objects.create(
            creator=creator or self.user, title=title,
            cosound=Cosound.get_or_create_from_layers([(s.pk, .75) for s in sounds]),
        )

    def test_all_commands_reject_get_anonymous_non_manager_disabled_and_missing_csrf(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        other = Client()
        other.force_login(self.other)
        anonymous = Client()
        for name in ACTIONS:
            with self.subTest(name=name):
                url = self.urls[name]
                self.assertEqual(self.client.get(url).status_code, 405)
                self.assertEqual(anonymous.post(url).status_code, 404)
                self.assertEqual(other.post(url).status_code, 404)
                self.assertEqual(csrf.post(url).status_code, 403)
                with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
                    self.assertEqual(self.client.post(url).status_code, 404)
        csrf.get(self.urls["playing"])
        result = csrf.post(
            self.urls["take-control"], {"expected": self.expected},
            content_type="application/json", HTTP_X_CSRFTOKEN=csrf.cookies["csrftoken"].value,
        )
        self.assertEqual(result.status_code, 200)

    def test_all_commands_conflict_on_changed_revision_mode_or_hold_even_before_argument_validation(self):
        for key, value in (
            ("revision", "old"), ("control_mode", "operator"),
            ("control_hold_until", "2030-01-01T00:00:00Z"),
        ):
            for name in ACTIONS:
                with self.subTest(name=name, key=key):
                    state = self.post(name, 409, expected={**self.expected, key: value})["state"]
                    self.assertEqual(self.precondition(state), self.expected)
                    self.assertEqual(state["version"], 2)
                    self.assertEqual(state["mix"][0]["gain"], .63)
                    self.assertIn("room", state)
                    self.assertNotIn("token", state["player"])
        self.assertFalse(SoundMix.objects.exists())

    @override_settings(OPERATOR_HOLD_DEFAULT_MINUTES=10)
    def test_control_only_writes_invalidate_older_views_and_preserve_timeline(self):
        original = self.expected
        sync = self.player.playback_sync
        controls = self.state()["player"]
        self.assertEqual(controls["control_mode"], "algorithm")
        self.assertIsNone(controls["control_hold_until"])
        self.assertFalse(controls["can_resume"])
        self.assertEqual(controls["mix_transition_seconds"], 2)
        start = timezone.now()
        self.post("take-control", hold_seconds=900)
        until = self.player.control_hold_until
        self.assertGreaterEqual(until, start + timedelta(seconds=900))
        self.assertLessEqual(until, timezone.now() + timedelta(seconds=900))
        self.assertEqual(self.player.playback_sync, sync)
        self.assertEqual(self.expected, self.precondition(self.state()))
        stale = self.post("stop", 409, expected=original)
        self.assertEqual(self.precondition(stale["state"]), self.expected)
        self.post("gain", sound_id=self.first.pk, gain=.4)
        self.assertEqual(self.player.control_hold_until, until)
        self.post("extend")
        self.assertEqual(self.player.control_hold_until, until)
        self.post("take-control")
        self.assertIsNone(self.player.control_hold_until)
        held = self.player.playback_sync
        self.post("return-to-algorithm")
        self.assertEqual(self.player.playback_sync, held)
        self.assertIsNone(self.player.control_hold_until)

    @override_settings(OPERATOR_HOLD_DEFAULT_MINUTES=120)
    def test_edits_and_extend_renew_from_now_and_reject_another_sessions_stale_timer(self):
        other = Client()
        other.force_login(self.user)
        self.assertTrue(self.state()["player"]["algorithm_enabled"])
        start = timezone.now()
        with patch("dashboard.views_playing.timezone.now", return_value=start):
            self.post("gain", sound_id=self.first.pk, gain=.4)
        self.assertEqual(self.player.control_hold_until, start + timedelta(hours=2))
        self.assertTrue(self.state()["player"]["algorithm_enabled"])
        self.assertEqual(self.expected, self.precondition(self.state()))
        with patch("dashboard.views_playing.timezone.now", return_value=start + timedelta(minutes=5)):
            self.post("gain", sound_id=self.first.pk, gain=.5)
        self.assertEqual(self.player.control_hold_until, start + timedelta(minutes=125))
        stale = self.precondition(other.get(self.urls["state"]).json())
        sync = self.player.playback_sync
        with patch("dashboard.views_playing.timezone.now", return_value=start + timedelta(minutes=15)):
            self.post("extend")
        self.assertEqual(self.player.control_hold_until, start + timedelta(minutes=135))
        self.assertEqual(self.player.playback_sync, sync)
        self.assertEqual(stale["revision"], self.expected["revision"])
        response = other.post(
            self.urls["algorithm"], {"enabled": False, "expected": stale}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.precondition(response.json()["state"]), self.expected)
        self.assertEqual(self.precondition(self.state()), self.expected)
        self.post("return-to-algorithm")
        self.assertIsNone(self.player.control_hold_until)
        self.assertEqual(self.player.playback_sync, sync)

    @override_settings(OPERATOR_HOLD_DEFAULT_MINUTES=7)
    def test_saving_takes_control_and_stopping_renews_even_after_deadline(self):
        start = timezone.now()
        with patch("dashboard.views_playing.timezone.now", return_value=start):
            self.post("save-mix", title="Room")
        self.assertEqual(self.player.control_hold_until, start + timedelta(minutes=7))
        with patch("dashboard.views_playing.timezone.now", return_value=start + timedelta(minutes=8)):
            self.post("stop")
        self.assertEqual(self.player.control_hold_until, start + timedelta(minutes=15))
        self.assertTrue(self.state()["player"]["can_resume"])

    def test_switch_disables_indefinitely_without_changing_the_mix(self):
        self.post("extend", 400)
        for invalid in (None, 0, 1, "false"):
            self.post("algorithm", 400, enabled=invalid)
        self.post("algorithm", 400)
        self.post("take-control", hold_seconds=60)
        before = self.player.playing, self.player.playback_sync
        self.post("algorithm", enabled=False, hold_seconds=60)
        self.assertEqual((self.player.playing, self.player.playback_sync), before)
        self.assertFalse(self.state()["player"]["algorithm_enabled"])
        self.assertIsNone(self.player.control_hold_until)
        self.post("extend", 400)
        for action, data in (
            ("gain", {"sound_id": self.first.pk, "gain": .5}),
            ("add", {"sound_id": self.second.pk}),
            ("remove", {"sound_id": self.first.pk}),
            ("save-mix", {"title": "Quiet"}),
            ("stop", {}), ("resume", {}), ("stop", {}),
        ):
            with self.subTest(action=action):
                self.post(action, **data)
                self.assertIsNone(self.player.control_hold_until)
        self.assertTrue(self.player.playing.paused)
        stopped = self.player.playback_sync
        self.post("algorithm", enabled=True)
        self.assertEqual(self.player.playback_sync, stopped)
        self.assertTrue(self.player.playing.paused)
        self.assertFalse(self.player.stopped_mix)
        self.assertIsNone(self.player.control_hold_until)
        self.assertTrue(self.state()["player"]["algorithm_enabled"])

    def test_staff_can_see_but_not_edit_control_fields(self):
        self.post("stop")
        self.client.force_login(self.other)
        response = self.client.get(reverse("admin:core_player_change", args=[self.player.pk]))
        self.assertContains(response, "Control mode")
        self.assertContains(response, "Operator")
        self.assertContains(response, "Control hold until")
        until = timezone.localtime(self.player.control_hold_until)
        self.assertContains(response, formats.date_format(until, "DATETIME_FORMAT"))
        for name in ("control_mode", "control_hold_until"):
            self.assertNotIn(name, response.context["adminform"].form.fields)

    def test_gain_uses_existing_envelope_closes_exposure_and_publishes(self):
        decision = AlgorithmDecision.objects.create(player=self.player, policy_version="v1", outcome="selected")
        exposure = PlaybackExposure.objects.create(
            player=self.player, opening_decision=decision, mix_key="old", layers=[],
        )
        self.player.current_exposure = exposure
        self.player.save(update_fields=["current_exposure"])
        before = self.player.playback_sync
        original = self.expected
        with patch("core.player_signals.publish_current_mix") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                self.post("gain", sound_id=self.first.pk, gain=0)
                publish.assert_not_called()
            publish.assert_called_once()
        exposure.refresh_from_db()
        self.assertIsNotNone(exposure.ended_at)
        self.assertIsNone(self.player.current_exposure)
        sync = self.player.playback_sync
        self.assertNotEqual(sync["revision"], before["revision"])
        self.assertEqual(sync["epoch"], before["epoch"])
        self.assertEqual(sync["fade_seconds"], 2)
        self.assertEqual(self.player.playing.layers[0].sound_gain, 0)
        self.assertFalse(self.player.sleeping)
        stale = self.post("gain", 409, sound_id=self.first.pk, gain=.1, expected=original)
        self.assertEqual(stale["state"]["mix"][0]["gain"], 0)
        with patch("core.player_signals.publish_current_mix") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                self.post("gain", sound_id=self.first.pk, gain=1)
            publish.assert_called_once_with(self.player.pk, "default", False)
        self.assertEqual(self.player.playing.layers[0].sound_gain, 1)

    def test_batch_gains_schedule_one_transition_and_conflict_as_one_edit(self):
        self.post("add", sound_id=self.second.pk)
        self.post("add", sound_id=self.sounds[2].pk)
        before = self.expected
        epoch = self.player.playback_sync["epoch"]
        with patch("core.player_signals.publish_current_mix") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                self.post("gains", gains={self.first.pk: 0, self.second.pk: .35})
                publish.assert_not_called()
            publish.assert_called_once()
        self.assertNotEqual(self.expected["revision"], before["revision"])
        self.assertEqual(self.player.playback_sync["epoch"], epoch)
        self.assertEqual(self.player.playback_sync["fade_seconds"], 2)
        stale = self.post("gains", 409, expected=before, gains={self.first.pk: 1, self.second.pk: 0})
        self.assertEqual(self.precondition(stale["state"]), self.expected)
        self.assertEqual([layer["gain"] for layer in stale["state"]["mix"]], [0, .35, 1])

    def test_batch_gains_validate_the_entire_edit_before_taking_control(self):
        self.player.playing.add_layer(self.second.pk)
        self.player.save(update_fields=["playing"])
        before = self.state()
        self.expected = self.precondition(before)
        first, second = self.first.pk, self.second.pk
        self.post("gains", 400)
        for gains in (
            None, [], {}, [1, 0], {"bad": .5}, {"9" * 5000: 0}, {first: 1, f"0{first}": .3},
            {first: 0, self.sounds[2].pk: 1}, {first: 1, second: .5, self.outside.pk: 0},
        ):
            self.post("gains", 400, gains=gains)
        for gain in (-.01, 1.01, None, "1", True, float("nan"), float("inf")):
            self.post("gains", 400, gains={first: 0, second: gain})
        self.player.program.collection.remove(self.second)
        self.post("gains", 400, gains={first: 0, second: .25})
        self.assertEqual(self.precondition(self.state()), self.expected)
        self.assertEqual(self.state()["mix"], before["mix"])

    def test_malformed_commands_do_not_take_control(self):
        for body in ("[1]", "null", "{", "{}"):
            response = self.client.post(self.urls["stop"], body, content_type="application/json")
            self.assertEqual(response.status_code, 400)
        for gain in (-.01, 1.01, None, "1", True, float("nan"), float("inf")):
            self.post("gain", 400, sound_id=self.first.pk, gain=gain)
        for seconds in (0, -5, True, "4", 10**40):
            self.post("take-control", 400, hold_seconds=seconds)
        self.post("gain", 400, sound_id=self.second.pk, gain=.2)
        self.post("add", 400, sound_id=True)
        self.post("remove", 400, sound_id=self.second.pk)
        self.post("resume", 400)
        self.assertEqual(self.player.control_mode, "algorithm")
        self.assertEqual(self.precondition(self.state()), self.expected)

    @override_settings(SOUND_MAX_SECONDS=180)
    def test_add_enforces_program_publication_uniqueness_and_limit(self):
        self.assertCountEqual(eligible_sounds(self.player), self.sounds)
        for sound in (self.first, self.draft, self.outside):
            self.post("add", 400, sound_id=sound.pk)
        self.assertEqual(self.player.control_mode, "algorithm")
        for sound in self.sounds[1:-1]:
            self.post("add", sound_id=sound.pk)
        self.post("add", 400, sound_id=self.sounds[-1].pk)
        self.assertEqual(len(self.player.playing.layers), 8)
        self.assertEqual(self.player.playing.layers[-1].sound_gain, 1)
        self.assertEqual(MAX_ALGORITHM_LAYERS, 5)

    @override_settings(SOUND_MAX_SECONDS=50)
    def test_eight_short_layers_can_be_added_saved_and_loaded_at_the_duration_limit(self):
        # Seven 30-second loops plus a 40-second player-only loop = 5 × 50.
        local = Sound.objects.create(
            title="Local", private_player=self.player, duration=40, embeddings=[0] * 5,
        )
        for sound in self.sounds[1:7] + [local]:
            self.post("add", sound_id=sound.pk)
        saved = self.post("save-mix", title="Eight short loops")["saved_mix"]
        playing = self.client.get(self.urls["playing"], HTTP_HX_REQUEST="true")
        library = self.client.get(self.urls["library"], HTTP_HX_REQUEST="true")
        self.assertContains(playing, 'data-max-layers="8"')
        self.assertContains(library, 'data-max-layers="8"')
        self.assertContains(library, saved["title"])
        self.post("stop")
        self.post("load-mix", mix_id=saved["id"])
        self.assertEqual(
            [layer.sound_id for layer in self.player.playing.layers],
            [sound.pk for sound in self.sounds[:7]] + [local.pk],
        )
        self.assertFalse(self.player.stopped_mix)
        self.assertEqual(len(player_mix(self.player)["layers"]), 8)

    @override_settings(SOUND_MAX_SECONDS=40)
    def test_long_or_unknown_layers_cannot_exceed_the_receiver_budget_on_add_or_load(self):
        # Four 30-second loops plus an unknown length leave 40 seconds.
        Sound.objects.filter(pk=self.sounds[4].pk).update(duration=None)
        sixth = self.sounds[5]
        Sound.objects.filter(pk=sixth.pk).update(duration=40.1)
        for sound in self.sounds[1:5]:
            self.post("add", sound_id=sound.pk)
        self.post("gain", sound_id=self.first.pk, gain=0)
        before = self.expected
        too_long = self.mix("Too long", self.sounds[:6])
        for action, data in (("add", {"sound_id": sixth.pk}), ("load-mix", {"mix_id": too_long.pk})):
            with self.subTest(action=action):
                error = self.post(action, 400, **data)["error"]
                self.assertIn("200 seconds", error)
                self.assertIn("40 seconds each", error)
                self.assertEqual(self.precondition(self.state()), before)
                self.assertEqual(len(self.player.playing.layers), 5)
        Sound.objects.filter(pk=sixth.pk).update(duration=None)
        self.post("add", sound_id=sixth.pk)
        self.assertEqual(len(self.player.playing.layers), 6)

    @override_settings(SOUND_MAX_SECONDS=10)
    def test_long_legacy_mixes_still_allow_gain_save_and_resume(self):
        original = self.mix("Long five", self.sounds[:5])
        self.post("load-mix", mix_id=original.pk)
        legacy = self.player.playing
        legacy.add_layer(self.sounds[5].pk)
        self.player.update(legacy)
        self.expected = self.precondition(self.state())
        self.post("gain", sound_id=self.first.pk, gain=.25)
        saved = self.post("save-mix", title="Long six")["saved_mix"]
        held = self.player.playing
        self.post("stop")
        self.post("load-mix", 400, mix_id=saved["id"])
        self.post("resume")
        self.assertEqual(self.player.playing, held)

    def test_remove_only_edits_the_mix_and_is_not_stop(self):
        saved = self.mix("Keep", [self.first])
        self.post("remove", sound_id=self.first.pk)
        self.assertTrue(eligible_sounds(self.player).filter(pk=self.first.pk).exists())
        self.assertTrue(saved.cosound.layers.filter(pk=self.first.pk).exists())
        self.assertFalse(self.player.sleeping)
        self.assertEqual(player_mix(self.player)["layers"], [])
        self.assertTrue(self.state()["player"]["editing_empty"])
        self.post("resume", 400)
        self.post("add", sound_id=self.first.pk)
        self.assertFalse(self.player.sleeping)
        self.assertFalse(self.state()["player"]["editing_empty"])

    def test_empty_editor_releases_to_standby_or_explicit_off(self):
        self.post("remove", sound_id=self.first.pk)
        self.post("return-to-algorithm")
        self.assertTrue(self.player.sleeping)
        self.assertFalse(self.state()["player"]["editing_empty"])
        self.post("add", sound_id=self.first.pk)
        self.post("remove", sound_id=self.first.pk)
        old = self.expected
        self.post("off")
        self.assertTrue(self.player.sleeping)
        self.assertFalse(self.state()["player"]["editing_empty"])
        self.post("add", 409, sound_id=self.first.pk, expected=old)

    def test_manual_wake_sleep_and_turn_off_have_distinct_wake_rules(self):
        Sound.objects.filter(pk=self.first.pk).update(file="sounds/rain.wav")
        self.post("wake", 400)
        self.post("sleep")
        self.assertTrue(self.player.sleeping)
        self.assertFalse(self.player.stopped_mix)
        self.assertIsNone(self.player.activated_at)
        self.assertFalse(self.state()["mix"])
        self.post("wake")
        self.assertFalse(self.player.sleeping)
        self.assertIsNotNone(self.player.activated_at)
        self.assertEqual([layer.sound_id for layer in self.player.playing.layers], [self.first.pk])
        self.post("off")
        self.assertTrue(self.player.sleeping)
        self.assertIsNone(self.player.control_hold_until)
        self.assertIsNone(Algorithm.awaken(self.player))
        self.assertTrue(self.player.sleeping)
        self.post("wake")
        self.assertFalse(self.player.sleeping)
        self.assertTrue(self.state()["player"]["algorithm_enabled"])

    def test_failed_wake_preserves_off_and_gives_an_actionable_reason(self):
        self.post("off")
        self.player.program.collection.clear()
        self.assertIn("published", self.post("wake", 400)["error"])
        self.assertTrue(self.player.sleeping)
        self.assertFalse(self.state()["player"]["algorithm_enabled"])
        self.player.program.collection.add(self.first)
        self.assertIn("audio", self.post("wake", 400)["error"])
        self.assertEqual(self.player.control_mode, "operator")

    def test_off_after_indefinite_pause_invalidates_stale_resume(self):
        self.post("algorithm", enabled=False)
        self.post("stop")
        paused = self.expected
        self.post("wake", 400)
        self.post("off")
        self.assertFalse(self.state()["player"]["can_resume"])
        self.post("resume", 409, expected=paused)
        self.post("resume", 400)
        self.post("sleep")
        self.assertTrue(self.state()["player"]["algorithm_enabled"])

    def test_mute_silences_receiver_outputs_without_losing_faders_or_loop_timing(self):
        self.post("mute", 400, muted=1)
        self.post("add", sound_id=self.second.pk)
        self.post("gain", sound_id=self.second.pk, gain=0)
        before = self.expected
        epoch = self.player.playback_sync["epoch"]
        now = timezone.now() + timedelta(seconds=20)
        with patch("django.utils.timezone.now", return_value=now):
            self.post("mute", muted=True)
        self.assertTrue(self.state()["player"]["muted"])
        self.assertFalse(self.player.sleeping)
        self.assertEqual(self.state()["mix"][0]["gain"], .63)
        self.assertEqual(self.expected["control_hold_until"], before["control_hold_until"])
        self.assertNotEqual(self.expected["revision"], before["revision"])
        self.assertEqual(self.player.playback_sync["previous_layers"], [{"sound_id": self.first.pk, "gain": .63}])
        self.post("mute", 409, expected=before, muted=True)
        request = RequestFactory().get("/")
        request.auth = self.player
        self.assertEqual(list(get_cosound(request).values()), [0, 0])
        self.assertEqual(get_player(request)["chime"]["volume"], 0)
        for mix in (get_player(request), player_mix(self.player)):
            self.assertEqual([layer["gain"] for layer in mix["layers"]], [0, 0])
        with patch("django.utils.timezone.now", return_value=now + timedelta(seconds=30)):
            self.post("gain", sound_id=self.first.pk, gain=.31)
            self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 0)
            self.post("mute", muted=False)
        self.assertEqual(self.player.playback_sync["previous_layers"], [])
        self.assertEqual(self.player.playback_sync["epoch"], epoch)
        self.assertEqual(list(get_cosound(request).values()), [.31, 0])
        self.assertFalse(self.state()["player"]["muted"])

    def test_pause_masks_only_receiver_gains_and_preserves_mix_and_loop_epoch(self):
        self.post("add", sound_id=self.second.pk)
        mix = self.player.playing
        before = self.player.playback_sync
        self.post("stop")
        self.assertFalse(self.player.sleeping)
        self.assertEqual(self.player.playing.layers, mix.layers)
        self.assertEqual([layer["gain"] for layer in self.state()["mix"]], [.63, 1])
        request = RequestFactory().get("/")
        request.auth = self.player
        self.assertEqual(list(get_cosound(request).values()), [0, 0])
        self.assertEqual(get_player(request)["chime"]["volume"], 0)
        for payload in (get_player(request), player_mix(self.player)):
            self.assertFalse(payload["sleeping"])
            self.assertEqual([layer["gain"] for layer in payload["layers"]], [0, 0])
        self.assertTrue(self.state()["player"]["can_resume"])
        self.assertEqual(self.player.playback_sync["fade_seconds"], 3)
        self.assertNotEqual(before["revision"], self.player.playback_sync["revision"])
        self.post("stop", 400)
        self.post("resume")
        self.assertEqual(self.player.playing, mix)
        self.assertEqual(self.player.playback_sync["fade_seconds"], 2)
        self.assertEqual(list(get_cosound(request).values()), [.63, 1])
        self.assertEqual(self.player.playback_sync["epoch"], before["epoch"])
        self.assertFalse(self.player.stopped_mix)
        self.assertFalse(self.player.sleeping)

    def test_paused_edits_preserve_silence_deadline_and_resume_from_actual_gain(self):
        start = timezone.now() + timedelta(seconds=20)
        with patch("django.utils.timezone.now", return_value=start):
            self.post("stop")
        with patch("django.utils.timezone.now", return_value=start + timedelta(seconds=1)):
            self.post("gain", sound_id=self.first.pk, gain=.81)
            self.assertAlmostEqual(self.player.playback_sync["previous_layers"][0]["gain"], .42)
            self.assertEqual(self.player.playback_sync["fade_seconds"], 2)
            self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 0)
        with patch("django.utils.timezone.now", return_value=start + timedelta(seconds=2)):
            self.post("resume")
            self.assertAlmostEqual(self.player.playback_sync["previous_layers"][0]["gain"], .21)
            self.assertEqual(player_mix(self.player)["layers"][0]["gain"], .81)

    def test_pause_is_independent_of_room_mute_and_clears_with_final_layer(self):
        self.post("mute", muted=True)
        self.post("stop")
        self.post("resume")
        self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 0)
        self.post("stop")
        self.post("mute", muted=False)
        self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 0)
        self.post("remove", sound_id=self.first.pk)
        self.assertFalse(self.player.can_resume)
        self.assertTrue(self.player.playing.editing_empty)
        self.post("add", sound_id=self.second.pk)
        self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 1)

    def test_paused_mix_cannot_revive_ineligible_layers(self):
        self.post("stop")
        self.player.program.collection.remove(self.first)
        self.post("resume", 400)
        self.assertTrue(self.player.playing.paused)
        self.assertFalse(self.player.sleeping)
        self.post("add", sound_id=self.second.pk)
        self.assertEqual([item["gain"] for item in player_mix(self.player)["layers"]], [0, 0])
        self.post("remove", sound_id=self.first.pk)
        self.post("resume")
        self.assertEqual(player_mix(self.player)["layers"][0]["gain"], 1)

    def test_legacy_stopped_mix_can_resume_but_cannot_replace_a_new_mix(self):
        self.player.stopped_mix = self.player.playing.model_dump()["layers"]
        self.player.playing = Prediction.new()
        self.player.save(update_fields=["playing", "stopped_mix"])
        self.expected = self.precondition(self.state())
        self.assertTrue(self.player.sleeping)
        self.assertTrue(self.player.can_resume)
        self.post("resume")
        self.assertEqual(self.player.playing.layers[0].sound_gain, .63)
        self.post("sleep")
        self.post("add", sound_id=self.second.pk)
        self.assertFalse(self.player.stopped_mix)
        self.post("resume", 400)

    def test_resume_restores_an_existing_legacy_mix_larger_than_the_add_limit(self):
        legacy = Prediction.new()
        for sound in self.sounds:
            legacy.add_layer(sound.pk, gain=.23)
        self.player.update(legacy)
        self.expected = self.precondition(self.state())
        self.post("stop")
        self.post("resume")
        self.assertEqual(self.player.playing, legacy)
        self.post("save-mix", 400, title="Too many")
        self.post("gains", gains={sound.pk: .33 for sound in self.sounds})
        self.assertTrue(all(layer.sound_gain == .33 for layer in self.player.playing.layers))

    def test_save_round_trip_uses_library_normalization_without_overwriting(self):
        before = self.player.playback_sync
        result = self.post("save-mix", title="  Clouds  ")
        saved = SoundMix.objects.get(creator=self.user, title="Clouds")
        self.assertEqual(result["saved_mix"], {"id": saved.pk, "title": "Clouds"})
        self.assertEqual(before, self.player.playback_sync)
        self.post("save-mix", title="Clouds")
        self.post("save-mix", 400, title="Overwrite")
        self.post("gain", sound_id=self.first.pk, gain=.25)
        self.post("save-mix", 400, title="clouds")
        self.assertEqual(SoundMix.objects.count(), 1)
        self.assertEqual(Cosound.objects.count(), 1)
        self.post("return-to-algorithm")
        self.post("load-mix", mix_id=saved.pk)
        self.assertEqual(self.player.playing.layers[0].sound_gain, .65)
        self.post("stop")
        self.post("save-mix", 400, title="Duplicate")
        self.post("gain", sound_id=self.first.pk, gain=.4)
        self.post("save-mix", title="Paused mix")

    def test_card_and_picker_keep_private_sounds_local_to_the_player(self):
        private = Sound.objects.create(
            title="Local", embeddings=[0] * 5, private_player=self.player, art="art/private.png",
        )
        self.post("add", sound_id=private.pk)
        self.post("gains", gains={self.first.pk: 0, private.pk: .75})
        saved = self.post("save-mix", title="Mixed")["saved_mix"]
        self.post("remove", sound_id=private.pk)
        self.post("load-mix", mix_id=saved["id"])
        public, local = self.state()["mix"]
        self.assertEqual((public["sound_id"], public["gain"]), (self.first.pk, 0))
        self.assertEqual((local["sound_id"], local["gain"]), (private.pk, .75))
        self.assertFalse(local["published"])
        self.assertFalse(local["saved"])
        art = reverse("dashboard:library-media", args=[self.player.pk, private.pk, "art"])
        self.assertEqual(local["artwork_url"], art)
        response = self.client.get(self.urls["playing"], HTTP_HX_REQUEST="true")
        self.assertContains(response, art)
        self.assertNotContains(response, private.art.name)
        self.assertContains(self.client.get(self.urls["library"], HTTP_HX_REQUEST="true"), saved["title"])

    def test_load_and_picker_are_owner_only_and_all_or_nothing(self):
        valid = self.mix("Available mix", [self.second])
        invalid = [
            self.mix("Other account", [self.first], creator=self.other),
            self.mix("Draft mix", [self.first, self.draft]),
            self.mix("Another room", [self.first, self.outside]),
            self.mix("Too many", self.sounds),
            self.mix("Duplicate", [self.first, self.first]),
            self.mix("Empty mix", []),
        ]
        response = self.client.get(self.urls["playing"], HTTP_HX_REQUEST="true")
        library = self.client.get(self.urls["library"], HTTP_HX_REQUEST="true")
        self.assertContains(library, valid.title)
        self.assertContains(response, f'data-gains-url="{self.urls["gains"]}"')
        self.assertContains(library, f'data-save-url="{self.urls["save-mix"]}"')
        self.assertContains(library, f'data-load-url="{self.urls["load-mix"]}"')
        self.assertContains(response, "data-sound-picker")
        self.assertContains(response, f'data-add-sound="{self.second.pk}"')
        self.assertContains(library, f'data-load="{valid.pk}"')
        self.assertContains(response, self.second.title)
        for title in (self.draft.title, self.outside.title):
            self.assertNotContains(response, title)
        for mix in invalid:
            self.assertNotContains(library, mix.title)
            self.post("load-mix", 400, mix_id=mix.pk)
        self.assertEqual(self.player.control_mode, "algorithm")
        self.assertEqual(self.player.playing.layers[0].sound_id, self.first.pk)
        self.post("load-mix", mix_id=valid.pk)
        self.assertEqual(self.player.playing.layers[0].sound_id, self.second.pk)
