from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from core.models import Manager, Player, PlayerProgram, Prediction, ProgramTrackReverb, Sound, User


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class ProgramTrackEffectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        manager = Manager.objects.create(user=User.objects.create_user(username="producer"), name="Producer")
        cls.player = Player.objects.create(manager=manager, name="Studio")
        cls.other = Player.objects.create(manager=manager, name="Office")
        cls.sound = Sound.objects.create(title="Rain", file="rain.wav", embeddings=[0] * 5)
        cls.program = cls.player.program
        for player in (cls.player, cls.other):
            player.program.collection.add(cls.sound)
            prediction = Prediction.new()
            prediction.add_layer(cls.sound.pk, 0.6)
            player.update(prediction)

    def state(self, player):
        response = self.client.get("/api/player", HTTP_X_API_KEY=player.token)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_program_effects_are_independent_of_track_volume_timeline_and_other_programs(self):
        original = self.state(self.player)
        self.assertEqual(original["track_reverb"], {"default": 1, "sounds": {}})
        self.assertIs(original["program_effects_enabled"], True)

        self.program.reverb_send_percent = 30
        self.program.save(update_fields=["reverb_send_percent"])
        override = ProgramTrackReverb.objects.create(program=self.program, sound=self.sound, send_percent=0)
        expected = {"default": .3, "sounds": {str(self.sound.pk): 0}}
        for enabled in (True, False, True):
            self.player.program_effects_enabled = enabled
            self.player.save(update_fields=["program_effects_enabled"])
            state = self.state(self.player)
            self.assertIs(state["program_effects_enabled"], enabled)
            self.assertEqual(state["track_reverb"], expected)
            self.assertEqual(state["layers"], original["layers"])
            self.assertEqual(state["playback_sync"], original["playback_sync"])
            other = self.state(self.other)
            self.assertIs(other["program_effects_enabled"], True)
            self.assertEqual(other["track_reverb"], {"default": 1, "sounds": {}})

        self.program.collection.remove(self.sound)
        self.assertEqual(self.state(self.player)["track_reverb"], expected)
        override.delete()
        self.assertEqual(self.state(self.player)["track_reverb"], {"default": .3, "sounds": {}})

    @patch("core.player_events.publish_player_changes")
    def test_effect_edits_notify_the_assigned_room_after_commit(self, publish):
        def expect_notification(write):
            publish.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                result = write()
                publish.assert_not_called()
            publish.assert_called_once_with((self.player.pk,))
            return result

        self.program.reverb_send_percent = 5
        expect_notification(lambda: self.program.save(update_fields=["reverb_send_percent"]))
        override = expect_notification(
            lambda: ProgramTrackReverb.objects.create(program=self.program, sound=self.sound, send_percent=50)
        )
        override.send_percent = 0
        expect_notification(lambda: override.save(update_fields=["send_percent"]))
        expect_notification(override.delete)
        self.player.program_effects_enabled = False
        expect_notification(lambda: self.player.save(update_fields=["program_effects_enabled"]))

    def test_storage_enforces_bounds_and_one_override_per_program_track(self):
        for percent in (-1, 101):
            with self.assertRaises(IntegrityError), transaction.atomic():
                PlayerProgram.objects.filter(pk=self.program.pk).update(reverb_send_percent=percent)
            with self.assertRaises(IntegrityError), transaction.atomic():
                ProgramTrackReverb.objects.create(program=self.program, sound=self.sound, send_percent=percent)
        ProgramTrackReverb.objects.create(program=self.program, sound=self.sound, send_percent=100)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProgramTrackReverb.objects.create(program=self.program, sound=self.sound, send_percent=10)
