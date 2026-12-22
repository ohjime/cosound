from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Manager, Player, Prediction, Sound, SpatialRoom, SpatialSpeaker, User
from core.player_mix import player_mix
from core.spatial_room import ReceiverPresence, register_outputs
from receivers.auth import authenticate_player
from receivers.models import Receiver, ReceiverStatus


@override_settings(
    OPERATOR_DASHBOARD_ENABLED=True,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class SystemTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="manager", email="a@example.org")
        cls.other = User.objects.create_user(username="other", email="b@example.org", is_staff=True, is_superuser=True)
        cls.player = Player.objects.create(manager=Manager.objects.create(user=cls.user, name="A"), name="Hall")
        cls.foreign = Player.objects.create(manager=Manager.objects.create(user=cls.other, name="B"), name="Deck")
        cls.sound = Sound.objects.create(title="Rain", embeddings=[0] * 5)
        mix = Prediction.new()
        mix.add_layer(cls.sound.pk, .7)
        cls.player.update(mix)
        cls.receiver, cls.secret = Receiver.provision(player=cls.player, name="North receiver")
        cls.receiver.instance_id = uuid4()
        cls.receiver.save(update_fields=["instance_id"])
        cls.private, _ = Receiver.provision(player=cls.foreign, name="Private receiver")
        register_outputs(cls.player.pk, ReceiverPresence(
            instance_id=cls.receiver.instance_id, name="Kitchen", channels=[0, 1, 2],
        ))
        cls.ids = [f"{cls.receiver.instance_id}:{i}" for i in range(3)]
        cls.urls = {
            route: reverse(f"dashboard:system-{route}", args=[cls.player.pk])
            for route in ("layout", "speakers", "test", "revoke", "delete")
        }

    def setUp(self):
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=10))
        self.client.force_login(self.user)

    def post(self, route, revision=0, **fields):
        return self.client.post(
            self.urls[route], {"revision": revision, **fields}, content_type="application/json",
        )

    def save(self, revision=0, **fields):
        return self.post("layout", revision, **{"enabled": True, "speakers": [], "tracks": [], **fields})

    def test_anonymous_other_manager_and_disabled_flag(self):
        def denied():
            self.assertEqual(self.client.get(self.urls["layout"]).status_code, 404)
            for route in self.urls:
                self.assertEqual(self.post(route).status_code, 404)

        self.client.logout()
        denied()
        self.client.force_login(self.other)
        denied()
        self.client.force_login(self.user)
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            denied()

    def test_methods_csrf_and_bad_commands(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        for route, url in self.urls.items():
            if route != "layout":
                self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(self.client.put(url).status_code, 405)
            self.assertEqual(csrf.post(url, {}, content_type="application/json").status_code, 403)
            self.assertEqual(self.client.post(url, b"{", content_type="application/json").status_code, 400)
            self.assertEqual(self.post(route, revision=True).status_code, 400)

    def test_permission_is_rechecked_under_lock(self):
        with patch("dashboard.views_system.can_operate", return_value=False) as check:
            self.assertEqual(self.save().status_code, 404)
            check.assert_called_once()
        self.assertFalse(SpatialRoom.objects.exists())

    def test_saved_loop_in_receiver_payload_and_stale_edits(self):
        before = player_mix(self.player)
        self.assertFalse(before["spatial_room"]["enabled"])
        points = [{"x": .1, "y": .2}, {"x": .5, "y": .6}, {"x": .2, "y": 1}]
        motion = {
            "scope": "room", "sound_id": self.sound.pk, "mode": "loop",
            "path": {"points": points, "seconds": 6},
        }
        now = timezone.now()
        with patch("core.spatial_room.timezone.now", return_value=now):
            response = self.save(motion=motion, speakers=[{"id": self.ids[0], "x": .3, "y": .4}])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["revision"], 1)
        self.assertEqual(self.save(enabled=False).status_code, 409)
        self.assertEqual(self.post("speakers", turn_off=self.ids[0]).status_code, 409)
        self.player.refresh_from_db()
        after = player_mix(self.player)
        self.assertEqual(after["playback_sync"], before["playback_sync"])
        room = after["spatial_room"]
        self.assertEqual(room["speakers"][0], {"id": self.ids[0], "x": .3, "y": .4})
        self.assertEqual(room["tracks"][0]["behavior"], {
            "mode": "loop", "points": points, "seconds": 6, "start_at": now.timestamp() + 2,
        })

    def test_bad_layout_cannot_change_program_or_another_player(self):
        motion = {"scope": "program", "sound_id": self.sound.pk, "mode": "stationary"}
        self.assertEqual(self.save(motion=motion).status_code, 403)
        self.assertEqual(self.save(tracks=[{"sound_id": self.sound.pk + 1, "x": 0, "y": 1}]).status_code, 409)
        self.assertEqual(self.save(speakers=[{"id": self.ids[0], "x": 2, "y": 1}]).status_code, 400)
        self.assertEqual(self.save(speakers=[{"id": f"{uuid4()}:0", "x": 0, "y": 1}]).status_code, 409)
        self.assertFalse(SpatialRoom.objects.exists())

    @patch("dashboard.views_system.publish_output_test")
    def test_room_mute_prevents_speaker_test_tones(self, publish):
        self.player.muted = True
        self.player.save(update_fields=["muted"])
        result = self.post("test", id=self.ids[0])
        self.assertEqual(result.status_code, 409)
        self.assertIn("Unmute", result.json()["error"])
        publish.assert_not_called()

    @patch("dashboard.views_system.publish_output_test")
    def test_group_switch_split_and_test_online_channels_only(self, publish):
        first, second, third = self.ids
        self.assertEqual(self.post("speakers", group=[first, first]).status_code, 400)
        grouped = self.post("speakers", group=[second, first]).json()
        self.assertEqual(grouped["speakers"][0]["channels"], [0, 1])
        self.assertEqual(self.post("test", id=second).status_code, 409)
        self.assertEqual(self.post("test", 1, id=first).status_code, 409)
        SpatialSpeaker.objects.filter(channel=2).update(last_seen=timezone.now() - timedelta(seconds=91))
        self.assertEqual(self.post("test", 1, id=third).status_code, 409)
        publish.assert_not_called()
        self.assertEqual(self.post("test", 1, id=second).json(), {"id": second, "channels": [0, 1]})
        publish.assert_called_once_with(self.player.pk, self.receiver.instance_id, [0, 1])
        publish.return_value = False
        self.assertEqual(self.post("test", 1, id=second).status_code, 503)
        self.assertEqual(self.post("speakers", 1, turn_off=second).json()["off"], [first, second])
        self.assertEqual(self.post("speakers", 2, turn_on=second).json()["off"], [])
        split = self.post("speakers", 3, ungroup=second).json()
        self.assertEqual(len(split["speakers"]), 3)

    def test_revoke_requires_current_assignments_and_player_credential(self):
        self.post("speakers", group=self.ids[:2])
        self.post("speakers", 1, turn_off=self.ids[0])
        response = self.client.get(self.urls["layout"])
        self.assertIn("no-store", response["Cache-Control"])
        for secret in (self.player.token, self.secret, self.receiver.token_hash, self.private.name):
            self.assertNotContains(response, secret)
        info, = response.json()["receivers"]
        self.assertEqual(info["name"], self.receiver.name)
        self.assertEqual(info["token_prefix"], self.receiver.token_prefix)
        self.assertEqual(info["instance_id"], str(self.receiver.instance_id))
        self.assertEqual(info["assignments"], ["Group · Kitchen · Ch 1 + Ch 2 · Off", "Kitchen · Ch 3"])
        confirm = {"receiver_id": info["id"], "confirmation": info["confirmation"]}
        self.assertEqual(self.post("revoke", 2, receiver_id=info["id"]).status_code, 400)
        self.assertEqual(self.post("revoke", 2, **{**confirm, "receiver_id": self.private.pk}).status_code, 404)
        self.assertEqual(self.post("revoke", 1, **confirm).status_code, 409)
        # Presence can unlink channels without changing the layout revision.
        register_outputs(self.player.pk, ReceiverPresence(
            instance_id=self.receiver.instance_id, name="Kitchen", channels=[0, 2],
        ))
        self.assertEqual(self.post("revoke", 2, **confirm).status_code, 409)
        self.assertFalse(Receiver.objects.filter(revoked_at__isnull=False).exists())
        details = self.client.get(self.urls["layout"]).json()
        self.assertEqual(details["groups"], [self.ids[0]])
        current, = details["receivers"]
        self.assertIn("Ch 2 (unlinked)", current["assignments"][0])
        confirm["confirmation"] = current["confirmation"]
        with patch("core.player_events.publish_player_changes") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.post("revoke", 2, **confirm).json(), {"revoked": info["id"]})
            publish.assert_called_once_with((self.player.pk,))
        self.assertEqual(self.post("revoke", 2, **confirm).status_code, 409)
        self.assertEqual(self.client.get(self.urls["layout"]).json()["receivers"], [])
        self.receiver.refresh_from_db()
        self.private.refresh_from_db()
        self.assertIsNotNone(self.receiver.revoked_at)
        self.assertIsNone(self.private.revoked_at)


    def installation(self, instance=None):
        selected = str(instance or self.receiver.instance_id)
        inventory = self.client.get(self.urls["layout"]).json()
        item = next(i for i in inventory["installations"] if i["instance_id"] == selected)
        return item, {
            "revision": inventory["revision"],
            "instance_id": selected,
            "confirmation": item["confirmation"],
        }

    def expire_receiver(self):
        old = timezone.now() - timedelta(seconds=120)
        SpatialSpeaker.objects.filter(player=self.player, instance_id=self.receiver.instance_id).update(last_seen=old)
        Receiver.objects.filter(pk=self.receiver.pk).update(last_seen_at=old)
        ReceiverStatus.objects.filter(player=self.player, instance_id=self.receiver.instance_id).update(received_at=old)

    def status(self, instance=None, receiver=None, **fields):
        return ReceiverStatus.objects.create(
            player=self.player, instance_id=instance or self.receiver.instance_id, receiver=receiver,
            software_version="test", revision=None, assets=[], audible=[], sent_at=0, **fields,
        )

    def test_delete_offline_credential_revokes_and_removes_only_its_installation(self):
        sibling, sibling_token = Receiver.provision(player=self.player, name="East")
        sibling.instance_id = uuid4()
        sibling.save(update_fields=["instance_id"])
        register_outputs(self.player.pk, ReceiverPresence(
            instance_id=sibling.instance_id, name="East", channels=[0],
        ))
        # Revocation keeps the credential row, but no report or output may survive.
        self.status(receiver=self.receiver)
        self.status(instance=sibling.instance_id, receiver=sibling)
        register_outputs(self.foreign.pk, ReceiverPresence(
            instance_id=self.receiver.instance_id, name="Elsewhere", channels=[0],
        ))
        self.post("speakers", group=self.ids[:2])
        self.expire_receiver()
        self.player.output_delays_ms = {str(self.receiver.instance_id): 21, str(sibling.instance_id): 50}
        self.player.save(update_fields=["output_delays_ms"])
        before = player_mix(self.player)
        item, payload = self.installation()
        self.assertFalse(item["online"])
        self.assertIn("Group", item["assignments"][0])
        self.assertEqual(item["credentials"][0]["id"], self.receiver.pk)
        with patch("core.player_events.publish_player_changes") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                result = self.post("delete", **payload)
            publish.assert_called_once_with((self.player.pk,))
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(result.json(), {"deleted": str(self.receiver.instance_id), "revision": 2})
        self.receiver.refresh_from_db()
        sibling.refresh_from_db()
        self.player.refresh_from_db()
        self.assertIsNotNone(self.receiver.revoked_at)
        self.assertIsNone(sibling.revoked_at)
        self.assertIsNone(authenticate_player(self.secret))
        self.assertEqual(authenticate_player(sibling_token).receiver.pk, sibling.pk)
        self.assertEqual(list(SpatialSpeaker.objects.filter(player=self.player).values_list("instance_id", flat=True)),
                         [sibling.instance_id])
        self.assertEqual(list(ReceiverStatus.objects.filter(player=self.player).values_list("instance_id", flat=True)),
                         [sibling.instance_id])
        self.assertTrue(SpatialSpeaker.objects.filter(player=self.foreign, instance_id=self.receiver.instance_id).exists())
        self.assertEqual(self.player.output_delays_ms, {str(sibling.instance_id): 50})
        self.assertEqual(player_mix(self.player)["playback_sync"], before["playback_sync"])
        self.assertEqual(self.post("delete", **payload).status_code, 409)
        self.assertNotIn(str(self.receiver.instance_id), [
            row["instance_id"] for row in self.client.get(self.urls["layout"]).json()["installations"]
        ])

    def test_delete_checks_all_recent_presence_signals_and_confirmation_at_write_time(self):
        self.status(receiver=self.receiver)
        self.expire_receiver()
        item, payload = self.installation()
        self.assertFalse(item["online"])
        # Every recent signal must independently block a stale confirmation.
        for model, query, field in (
            (SpatialSpeaker, {"player": self.player, "instance_id": self.receiver.instance_id, "channel": 1}, "last_seen"),
            (Receiver, {"pk": self.receiver.pk}, "last_seen_at"),
            (ReceiverStatus, {"player": self.player, "instance_id": self.receiver.instance_id}, "received_at"),
        ):
            with self.subTest(field=field):
                model.objects.filter(**query).update(**{field: timezone.now()})
                self.assertTrue(self.installation()[0]["online"])
                result = self.post("delete", **payload)
                self.assertEqual(result.status_code, 409)
                self.assertIn("recently", result.json()["error"])
                self.expire_receiver()
        # An additional credential bound after the user opened the dialog
        # changes the confirmed inventory even if it is itself offline.
        extra, _ = Receiver.provision(player=self.player, name="Another credential")
        extra.instance_id = self.receiver.instance_id
        extra.save(update_fields=["instance_id"])
        self.assertEqual(self.post("delete", **payload).status_code, 409)
        self.assertFalse(Receiver.objects.filter(revoked_at__isnull=False).exists())

    def test_delete_legacy_installation_forgets_outputs_not_the_shared_vote_key(self):
        instance = uuid4()
        key = self.player.token
        register_outputs(self.player.pk, ReceiverPresence(instance_id=instance, name="Old unit", channels=[0]))
        SpatialSpeaker.objects.filter(player=self.player, instance_id=instance).update(last_seen=None)
        self.status(instance=instance, received_at=timezone.now() - timedelta(seconds=100))
        item, payload = self.installation(instance)
        self.assertFalse(item["online"])
        self.assertEqual(item["credentials"], [])
        self.assertEqual(self.post("delete", **payload).status_code, 200)
        self.assertFalse(SpatialSpeaker.objects.filter(player=self.player, instance_id=instance).exists())
        self.assertFalse(ReceiverStatus.objects.filter(player=self.player, instance_id=instance).exists())
        self.player.refresh_from_db()
        self.receiver.refresh_from_db()
        self.assertEqual(self.player.token, key)
        self.assertIsNone(self.receiver.revoked_at)
        self.assertEqual(self.post("delete", **{**payload, "instance_id": str(uuid4()), "revision": 1}).status_code, 409)
