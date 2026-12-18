from datetime import timedelta
from itertools import product
from unittest.mock import patch

from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from core.models import (
    AlgorithmDecision,
    Listener,
    ListenerPresence,
    Manager,
    Player,
    Prediction,
    Sound,
    User,
)
from core.predict import Algorithm, random_predictor, stable_preference_predictor
from core.prediction import select_mix
from vote.models import Vote
from vote.views import submit_vote


POLICIES = (random_predictor, stable_preference_predictor)


class OperatorPredictionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = User.objects.create_user(username="manager", email="manager@example.com")
        cls.manager = Manager.objects.create(user=user, name="Manager")
        cls.listener = Listener.objects.create(
            user=User.objects.create_user(username="guest", email="guest@example.com")
        )
        cls.held = Sound.objects.create(
            published=True, title="Wind", file="sounds/wind.wav", embeddings=[0] * 5,
        )
        cls.candidate = Sound.objects.create(
            published=True, title="Rain", file="sounds/rain.wav", embeddings=[0] * 5,
        )
        cls.candidate.tags.add("rain")
        cls.listener.collection.add(cls.candidate)

    def held_player(self, *, until=None):
        # The held sound has left the program. Both policies would normally
        # repair this on NFC activation and replace it for an active listener.
        playing = Prediction.new()
        playing.add_layer(self.held.pk, gain=0.4)
        player = Player.objects.create(
            manager=self.manager, name="Room", control_mode="operator", playing=playing,
            control_hold_until=until,
        )
        player.program.collection.add(self.candidate)
        return player

    def assert_held(self, player):
        before = player.playing, player.playback_sync, player.stopped_mix
        until = player.control_hold_until
        player.refresh_from_db()
        self.assertEqual(player.control_mode, "operator")
        self.assertEqual(player.control_hold_until, until)
        self.assertEqual((player.playing, player.playback_sync, player.stopped_mix), before)
        self.assertFalse(AlgorithmDecision.objects.filter(player=player).exists())

    def tap(self, player):
        # awaken refreshes its argument. Keep our before-state for assert_held.
        return Algorithm.awaken(Player.objects.get(pk=player.pk), self.listener)

    def expire(self, player):
        player.control_hold_until = timezone.now() - timedelta(seconds=1)
        player.save(update_fields=["control_hold_until"])

    def assert_released(self, player):
        player.refresh_from_db()
        self.assertEqual(player.control_mode, "algorithm")
        self.assertIsNone(player.control_hold_until)
        self.assertEqual(player.stopped_mix, [])

    def test_pause_survives_hold_expiry_and_listener_activation(self):
        for policy in POLICIES:
            with self.subTest(policy=policy.name):
                player = self.held_player()
                player.playing.paused = True
                player.save(update_fields=["playing"])
                self.expire(player)
                self.assertEqual(policy.call(player_id=player.pk), 0)
                self.assertIsNone(self.tap(player))
                self.assert_held(player)
                self.assertFalse(player.sleeping)

    def test_active_listener_changes_mix_only_after_expiry(self):
        for policy in POLICIES:
            with self.subTest(policy=policy.name):
                player = self.held_player(until=timezone.now() + timedelta(minutes=5))
                ListenerPresence.objects.create(player=player, listener=self.listener)
                policy.call(player_id=player.pk)
                self.assert_held(player)

                self.expire(player)
                with patch.object(Player, "announce"):
                    self.assertEqual(policy.call(player_id=player.pk), 1)
                self.assert_released(player)
                self.assertEqual(
                    [layer.sound_id for layer in player.playing.layers], [self.candidate.pk]
                )

    def test_inactivity_cannot_sleep_a_held_player(self):
        for policy in POLICIES:
            with self.subTest(policy=policy.name):
                player = self.held_player()
                policy.call(player_id=player.pk)
                self.assert_held(player)
                self.assertFalse(player.sleeping)

    def test_idle_room_returns_to_algorithm_at_the_hold_deadline(self):
        deadline = timezone.now() + timedelta(hours=2)
        for policy in POLICIES:
            with self.subTest(policy=policy.name):
                player = self.held_player(until=deadline)
                with patch("core.predict.timezone.now", return_value=deadline - timedelta(seconds=1)):
                    policy.call(player_id=player.pk)
                self.assert_held(player)
                self.assertFalse(player.sleeping)

                with patch("core.predict.timezone.now", return_value=deadline):
                    policy.call(player_id=player.pk)
                self.assert_released(player)
                self.assertTrue(player.sleeping)
                self.assertFalse(player.playing)

    def test_nfc_taps_preserve_timed_and_indefinite_holds_including_stop(self):
        deadline = timezone.now() + timedelta(minutes=5)
        for policy, until in product(POLICIES, (None, deadline)):
            with (
                self.subTest(policy=policy.name, until=until),
                override_settings(COSOUND_CORE_PREDICTOR=policy.module_path),
            ):
                player = self.held_player(until=until)
                self.assertIsNone(self.tap(player))
                self.assert_held(player)

                player.program.collection.add(self.held)
                player.playing.add_layer(self.candidate.pk, gain=0)
                player.save(update_fields=["playing"])
                held = player.playing
                self.assertEqual(self.tap(player), held)
                self.assert_held(player)

                player.stopped_mix = held.model_dump()["layers"]
                player.playing = Prediction.new()
                player.save(update_fields=["playing", "stopped_mix"])
                self.assertIsNone(self.tap(player))
                self.assert_held(player)
                self.assertTrue(player.sleeping)

                self.expire(player)
                with patch.object(Player, "announce"):
                    self.assertIsNotNone(self.tap(player))
                self.assert_released(player)
                self.assertFalse(player.sleeping)

    @override_settings(COSOUND_CORE_PREDICTOR="core.predict.stable_preference_predictor")
    def test_expired_hold_drops_muted_layers_even_when_retaining_the_baseline(self):
        player = self.held_player()
        player.program.collection.add(self.held)
        player.program.baseline = self.held
        player.program.save(update_fields=["baseline"])
        player.playing.add_layer(self.candidate.pk, gain=0)
        player.save(update_fields=["playing"])
        self.expire(player)

        with patch.object(Player, "announce"):
            self.assertIsNotNone(Algorithm.awaken(player))
        self.assert_released(player)
        self.assertEqual(
            [(layer.sound_id, layer.sound_gain) for layer in player.playing.layers],
            [(self.held.pk, 0.4)],
        )

    def test_stable_rechecks_control_after_scoring_even_if_mix_is_identical(self):
        player = self.held_player()
        player.control_mode = "algorithm"
        player.save(update_fields=["control_mode"])
        ListenerPresence.objects.create(player=player, listener=self.listener)

        def take_control(**kwargs):
            result = select_mix(**kwargs)
            self.assertTrue(result.changed)
            Player.objects.filter(pk=player.pk).update(control_mode="operator")
            return result

        with patch("core.prediction.live.select_mix", side_effect=take_control):
            stable_preference_predictor.call(player_id=player.pk)
        self.assert_held(player)

    @patch("core.player_events.publish_player_vote")
    def test_operator_mix_still_records_presence_votes_and_chimes(self, publish):
        player = self.held_player()
        player.program.collection.add(self.held)
        request = RequestFactory().post("/", {"pleasant": "1"})
        request.GET = {"player": player.token}
        request.htmx = True
        request.user = self.listener.user
        with self.captureOnCommitCallbacks(execute=True):
            response = submit_vote(request)
        self.assertIn("vote-success", response["HX-Trigger"])
        vote = Vote.objects.get(player=player, voter=self.listener)
        self.assertTrue(
            ListenerPresence.objects.filter(player=player, listener=self.listener).exists()
        )
        publish.assert_called_once_with(player.pk, vote.pk, Vote.UPVOTE)
        self.assert_held(player)
