"""Exercise the admin and installation endpoints used to place and render a room."""

from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Manager, Player, Prediction, Sound, SpatialSpeaker, User


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class SpatialRoomTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="operator", password="pw")
        self.manager = Manager.objects.create(user=self.user, name="Operator")
        self.player = Player.objects.create(manager=self.manager, name="Studio")
        self.other = Player.objects.create(manager=self.manager, name="Lobby")
        self.sound = Sound.objects.create(title="Rain", file="rain.wav", embeddings=[0] * 5)
        prediction = Prediction.new()
        prediction.add_layer(self.sound.pk, 0.6)
        self.player.update(prediction)
        self.client.force_login(self.user)
        self.url = reverse("admin:core_player_room_layout", args=[self.player.pk])
        self.instance = str(uuid4())

    def register(self, channels, *, instance=None, player=None):
        response = self.client.post(
            "/api/spatial/presence",
            {"instance_id": instance or self.instance, "channels": channels, "name": "Kitchen"},
            content_type="application/json", HTTP_X_API_KEY=(player or self.player).token,
        )
        self.assertEqual(response.status_code, 200, response.content)

    def save(self, revision=0, **changes):
        return self.client.post(
            self.url,
            {"revision": revision, "enabled": True, "speakers": [], "tracks": [], **changes},
            content_type="application/json",
        )

    def state(self, player=None):
        response = self.client.get("/api/player", HTTP_X_API_KEY=(player or self.player).token)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_admin_edit_reaches_player_replicas_and_preserves_mix(self):
        self.register([0, 1])
        self.register([0], instance=str(uuid4()))
        room = self.client.get(self.url).json()
        self.assertEqual(room["tracks"], [{"sound_id": self.sound.pk, "title": "Rain", "x": .5, "y": .5}])
        self.assertFalse(room["enabled"])
        speakers = room["speakers"]
        self.assertEqual(len({s["id"] for s in speakers}), 3)
        self.assertTrue(all(s["online"] for s in speakers))
        previous = self.state()
        track = {"sound_id": self.sound.pk, "x": .1, "y": 0}
        node = {"id": speakers[0]["id"], "x": 1, "y": 0}
        with patch("core.player_events.publish_player_changes") as published:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.save(tracks=[track], speakers=[node])
            published.assert_called_once_with((self.player.pk,))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["revision"], 1)
        state = self.state()
        self.assertEqual(state["playback_sync"], previous["playback_sync"])
        self.assertEqual(state["layers"], previous["layers"])
        room = state["spatial_room"]
        self.assertTrue(room["enabled"])
        self.assertEqual(room["tracks"], [track])
        self.assertEqual(room["speakers"][0], node)
        self.assertEqual(self.state(self.other)["spatial_room"]["speakers"], [])
        self.assertEqual(self.save(enabled=False).status_code, 409)
        self.assertTrue(self.state()["spatial_room"]["enabled"])

    def test_returning_layers_keep_their_position_through_a_prediction_change(self):
        moved = {"sound_id": self.sound.pk, "x": 0.2, "y": 0.3}
        self.assertEqual(self.save(tracks=[moved]).status_code, 200)
        replacement = Prediction.new()
        replacement.add_layer(self.sound.pk + 1, 0.8)
        with patch("core.models.timezone.now", return_value=timezone.now() + timedelta(seconds=30)):
            self.player.update(replacement)
        room = self.state()["spatial_room"]
        self.assertIn(moved, room["tracks"])
        self.assertIn({"sound_id": self.sound.pk + 1, "x": 0.5, "y": 0.5}, room["tracks"])
        self.assertEqual(len(self.client.get(self.url).json()["tracks"]), 1)
        original = Prediction.new()
        original.add_layer(self.sound.pk, 0.4)
        self.player.update(original)
        self.assertEqual(self.client.get(self.url).json()["tracks"][0], {**moved, "title": "Rain"})

    def test_reconnect_expiry_channel_changes_and_namespace(self):
        self.register([0, 1])
        self.register([0], player=self.other)
        speaker_id = self.instance + ":1"
        self.save(speakers=[{"id": speaker_id, "x": .4, "y": .1}])
        SpatialSpeaker.objects.filter(player=self.player).update(last_seen=timezone.now()-timedelta(seconds=95))
        self.assertEqual(self.state()["spatial_room"]["speakers"], [])
        self.assertTrue(all(not s["online"] for s in self.client.get(self.url).json()["speakers"]))
        self.register([1])
        self.assertEqual(self.state()["spatial_room"]["speakers"], [{"id": speaker_id, "x": .4, "y": .1}])
        self.register([0, 1])
        self.assertEqual(len(self.state()["spatial_room"]["speakers"]), 2)
        independent = self.client.get(reverse("admin:core_player_room_layout", args=[self.other.pk])).json()
        self.assertEqual([(s["id"], s["online"]) for s in independent["speakers"]], [(self.instance + ":0", True)])
        with self.captureOnCommitCallbacks() as events:
            self.register([1, 0])
        self.assertEqual(len(events), 0)

    def test_invalid_and_foreign_positions_cannot_partially_save(self):
        self.register([1], player=self.other)
        for node in [
            {"sound_id": self.sound.pk, "x": 1.01, "y": 0},
            {"sound_id": self.sound.pk, "x": True, "y": 0},
            {"sound_id": self.sound.pk, "x": float("nan"), "y": 0},
        ]:
            with self.subTest(node=node):
                self.assertEqual(self.save(tracks=[node]).status_code, 400)
        self.assertEqual(self.save(speakers=[{"id": self.instance + ":1", "x": .5, "y": .5}]).status_code, 409)
        self.assertEqual(self.save(tracks=[{"sound_id": self.sound.pk + 9, "x": .5, "y": .5}]).status_code, 409)
        self.assertEqual(self.client.get(self.url).json()["revision"], 0)

    def test_requires_player_key_and_admin_permissions_and_csrf(self):
        presence = {"instance_id": self.instance, "channels": [0], "name": "Bedroom"}
        self.assertEqual(self.client.post("/api/spatial/presence", presence, content_type="application/json").status_code, 401)
        invalid = self.client.post("/api/spatial/presence", {**presence, "channels": [True]}, content_type="application/json",
                                   HTTP_X_API_KEY=self.player.token)
        self.assertEqual(invalid.status_code, 422)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.url, {}).status_code, 403)
        viewer = User.objects.create_user(username="viewer", email="viewer@example.com", is_staff=True)
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_player"))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.save().status_code, 403)

    def test_speaker_test_sounds_only_an_online_output_of_this_player(self):
        url = reverse("admin:core_player_room_test", args=[self.player.pk])
        self.register([0, 1])
        self.register([0], instance=str(uuid4()), player=self.other)
        foreign = self.client.get(reverse("admin:core_player_room_layout", args=[self.other.pk])).json()["speakers"][0]["id"]

        def press(output_id):
            return self.client.post(url, {"id": output_id}, content_type="application/json")

        with patch("core.admin.publish_output_test", return_value=True) as published:
            response = press(self.instance + ":1")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(response.json(), {"id": self.instance + ":1"})
            published.assert_called_once()
            self.assertEqual(published.call_args.args[0], self.player.pk)
            self.assertEqual((str(published.call_args.args[1]), published.call_args.args[2]), (self.instance, 1))
            published.reset_mock()
            for output_id in [foreign, self.instance + ":7", "not-a-uuid:0", self.instance + ":-1", self.instance]:
                with self.subTest(output_id=output_id):
                    self.assertEqual(press(output_id).status_code, 409)
            self.assertEqual(self.client.post(url, {"id": 3}, content_type="application/json").status_code, 400)
            self.assertEqual(self.client.post(url, "{", content_type="application/json").status_code, 400)
            self.assertEqual(self.client.get(url).status_code, 405)
            SpatialSpeaker.objects.filter(player=self.player).update(last_seen=timezone.now() - timedelta(seconds=95))
            self.assertEqual(press(self.instance + ":1").status_code, 409)
            published.assert_not_called()
        self.register([0, 1])
        with patch("core.admin.publish_output_test", return_value=False):
            self.assertEqual(press(self.instance + ":1").status_code, 503)

    def test_speaker_test_needs_change_permission_and_csrf(self):
        url = reverse("admin:core_player_room_test", args=[self.player.pk])
        self.register([0])
        body = {"id": self.instance + ":0"}
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(url, body, content_type="application/json").status_code, 403)
        viewer = User.objects.create_user(username="viewer", email="viewer@example.com", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_player"))
        self.client.force_login(viewer)
        with patch("core.admin.publish_output_test") as published:
            self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 403)
        published.assert_not_called()
