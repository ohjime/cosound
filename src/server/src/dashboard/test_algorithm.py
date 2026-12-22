from unittest.mock import patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import Manager, Player, PlayerProgram, Prediction, Sound, User
from .views_algorithm import PROGRAM_FIELDS, PLAYER_FIELDS, _version


@override_settings(OPERATOR_DASHBOARD_ENABLED=True)
class AlgorithmSettingsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="operator", email="operator@example.org")
        cls.other = User.objects.create_user(username="other", email="other@example.org")
        cls.player = Player.objects.create(
            name="Room", manager=Manager.objects.create(user=cls.user, name="Venue"),
        )
        # Even sharing a public post with another room does not share the policy.
        cls.foreign_program = PlayerProgram.objects.create(post=cls.player.program.post)
        cls.foreign = Player.objects.create(
            name="Other room", manager=Manager.objects.create(user=cls.other, name="Other"),
            program=cls.foreign_program,
        )
        cls.baseline = Sound.objects.create(
            title="Rain", file="sounds/rain.wav", published=True, embeddings=[0] * 5,
        )
        cls.outside = Sound.objects.create(
            title="Unrelated", file="sounds/outside.wav", published=True, embeddings=[0] * 5,
        )
        cls.private = Sound.objects.create(
            title="Private", file="sounds/private.wav", private_player=cls.player,
            embeddings=[0] * 5,
        )
        cls.player.program.collection.add(cls.baseline, cls.private)
        prediction = Prediction.new()
        prediction.add_layer(cls.baseline.pk, .6)
        cls.player.update(prediction)
        cls.url = reverse("dashboard:algorithm-settings", args=[cls.player.pk])

    def setUp(self):
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=1))
        self.client.force_login(self.user)

    def data(self, **updates):
        self.player.refresh_from_db()
        program = self.player.program
        values = {
            name: getattr(program, "baseline_id" if name == "baseline" else name)
            for name in PROGRAM_FIELDS
        }
        values.update({name: getattr(self.player, name) for name in PLAYER_FIELDS})
        return {
            **{name: "" if value is None else value for name, value in values.items()},
            "version": _version(self.player), **updates,
        }

    def test_renders_all_controls_and_only_room_candidates(self):
        for htmx in ("true", "false"):
            response = self.client.get(self.url, HTTP_HX_REQUEST=htmx)
            self.assertContains(response, 'data-algorithm-editor')
            self.assertContains(response, "Algorithm settings")
            for name in PROGRAM_FIELDS + PLAYER_FIELDS:
                self.assertContains(response, f'name="{name}"')
            self.assertContains(response, "Rain")
            self.assertNotContains(response, "Unrelated")
            self.assertNotContains(response, ">Private</option>")
            self.assertNotContains(response, self.player.token)
            self.assertIn("no-store", response["Cache-Control"])

    def test_permissions_feature_flag_and_csrf(self):
        data = self.data()
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, data).status_code, 404)
        self.client.force_login(self.user)
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            self.assertEqual(self.client.get(self.url).status_code, 404)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.url, data).status_code, 403)

    def test_save_all_settings_atomically_keeps_live_mix_mode_and_other_program(self):
        data = self.data(
            algorithm_refresh_interval_seconds=10, algorithm_active_listener_minutes=3,
            algorithm_sleep_after_minutes=15, algorithm_min_layers=1, algorithm_max_layers=4,
            algorithm_minimum_hold_seconds=60, algorithm_maximum_stay_seconds=180,
            algorithm_disagreement_penalty=.8, algorithm_exploration_probability=.25,
            algorithm_exploration_size=3, baseline=self.baseline.pk,
            mix_transition_seconds=4, state_refresh_interval_seconds=7,
        )
        mode, prediction, timeline = self.player.control_mode, self.player.playing, self.player.playback_sync
        self.foreign_program.refresh_from_db()
        foreign_before = {name: getattr(self.foreign_program, name) for name in PROGRAM_FIELDS}
        response = self.client.post(self.url, data, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Settings saved")
        self.assertNotContains(response, 'data-dashboard-tab="algorithm"')
        self.player.refresh_from_db()
        self.assertEqual(self.player.playing, prediction)
        self.assertEqual(self.player.control_mode, mode)
        self.assertEqual(self.player.playback_sync, timeline)
        for name in PROGRAM_FIELDS:
            self.assertEqual(getattr(self.player.program, "baseline_id" if name == "baseline" else name), data[name])
        for name in PLAYER_FIELDS:
            self.assertEqual(getattr(self.player, name), data[name])
        self.foreign_program.refresh_from_db()
        self.assertEqual({name: getattr(self.foreign_program, name) for name in PROGRAM_FIELDS}, foreign_before)
        self.assertEqual(self.player.program.post_id, self.foreign_program.post_id)

    def test_invalid_values_and_unrelated_fields_never_mutate_settings(self):
        checks = (
            {"algorithm_refresh_interval_seconds": 0},
            {"algorithm_min_layers": 4, "algorithm_max_layers": 2},
            {"algorithm_active_listener_minutes": 10, "algorithm_sleep_after_minutes": 2},
            {"algorithm_minimum_hold_seconds": 100, "algorithm_maximum_stay_seconds": 50},
            {"algorithm_exploration_probability": 2},
            {"algorithm_disagreement_penalty": "nan"},
            {"algorithm_exploration_size": 0},
            {"baseline": self.outside.pk}, {"baseline": self.private.pk},
            {"mix_transition_seconds": 61}, {"state_refresh_interval_seconds": 4},
            {"manager": self.other.pk}, {"control_mode": "operator"},
        )
        original = self.data()
        for values in checks:
            with self.subTest(values=values):
                response = self.client.post(self.url, {**original, **values}, HTTP_HX_REQUEST="true")
                self.assertContains(response, 'role="alert"')
                self.assertNotContains(response, "Settings saved")
                self.assertEqual(self.data(), original)

    def test_stale_settings_are_reloaded_and_not_overwritten(self):
        data = self.data(algorithm_refresh_interval_seconds=35)
        PlayerProgram.objects.filter(pk=self.player.program_id).update(algorithm_refresh_interval_seconds=20)
        response = self.client.post(self.url, data, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Settings changed elsewhere")
        self.player.refresh_from_db()
        self.assertEqual(self.player.program.algorithm_refresh_interval_seconds, 20)
        self.assertNotEqual(self.data()["version"], data["version"])
