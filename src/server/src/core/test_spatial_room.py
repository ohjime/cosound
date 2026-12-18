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

    def test_motion_default_and_local_override_preserve_the_live_prediction(self):
        before = self.state()
        path = {"start": {"x": 0, "y": .5}, "end": {"x": 1, "y": .5}, "seconds": 6}
        sweep = {"sound_id": self.sound.pk, "scope": "program", "mode": "sweep", "path": path}
        now = timezone.now()
        with patch("core.spatial_room.timezone.now", return_value=now):
            response = self.save(motion=sweep)
        self.assertEqual(response.status_code, 200, response.content)
        state = self.state()
        self.assertEqual(state["layers"], before["layers"])
        self.assertEqual(state["playback_sync"], before["playback_sync"])
        self.assertEqual(state["spatial_room"]["tracks"][0]["motion"],
                         {**path, "start_at": now.timestamp() + 2})
        self.player.program.refresh_from_db()
        self.assertEqual(self.player.program.track_motion_defaults, {str(self.sound.pk): path})
        self.assertEqual(self.state(self.other)["spatial_room"]["tracks"], [])
        stop = {"sound_id": self.sound.pk, "scope": "room", "mode": "stationary"}
        self.assertEqual(self.save(1, motion=stop).status_code, 200)
        self.assertNotIn("motion", self.state()["spatial_room"]["tracks"][0])
        self.assertEqual(self.save(1, motion=stop).status_code, 409)
        self.assertEqual(self.save(2, motion={**stop, "mode": "inherit"}).status_code, 200)
        self.assertIn("motion", self.state()["spatial_room"]["tracks"][0])

    def test_motion_rejects_invalid_input_and_unrelated_tracks(self):
        path = {"start": {"x": 0, "y": .5}, "end": {"x": 1, "y": .5}, "seconds": 6}
        motion = {"sound_id": self.sound.pk, "scope": "room", "mode": "sweep", "path": path}
        self.assertEqual(self.save(motion={**motion, "path": {**path, "seconds": 100}}).status_code, 400)
        self.assertEqual(self.save(motion={**motion, "sound_id": self.sound.pk + 1}).status_code, 409)
        self.assertEqual(self.client.get(self.url).json()["revision"], 0)

    def test_new_modes_are_independent_of_legacy_motion_field(self):
        before = self.state()
        point = {"x": 0, "y": .5}
        end = {"x": 1, "y": .5}
        default = {"sound_id": self.sound.pk, "scope": "room"}
        cases = [
            ("pingpong", {"start": point, "end": end, "seconds": 6}),
            ("loop", {"points": [point, end, {"x": .5, "y": 1}], "seconds": 8}),
            ("shuffle", {"seconds": 2}),
        ]
        for revision, (mode, path) in enumerate(cases):
            response = self.save(revision, motion={**default, "mode": mode, "path": path})
            self.assertEqual(response.status_code, 200, response.content)
            state = self.state()
            track = state["spatial_room"]["tracks"][0]
            self.assertNotIn("motion", track)
            self.assertEqual(track["behavior"]["mode"], mode)
            self.assertEqual(track["behavior"]["seconds"], path["seconds"])
            self.assertEqual(before["playback_sync"], state["playback_sync"])
        seed = track["behavior"]["seed"]
        self.assertEqual(self.state()["spatial_room"]["tracks"][0]["behavior"]["seed"], seed)
        self.assertEqual(self.save(3, motion={**default, "mode": "loop",
                             "path": {"points": [point] * 3}}).status_code, 400)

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

    def test_calibration_schedules_both_orders_and_saves_relative_delay(self):
        url = reverse("admin:core_player_calibration", args=[self.player.pk])
        self.register([0, 1])
        other = str(uuid4())
        self.register([0], instance=other)
        with patch("core.speaker_calibration.publish_calibration", return_value=True) as publish:
            response = self.client.post(url, {
                "action": "play", "outputs": [self.instance + ":0", other + ":0"],
            }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual([p["receiver"] for p in result["plan"][:4]], [0, 1, 1, 0])
        self.assertEqual(len(publish.call_args.args[1][0]["times"]), 4)
        with self.captureOnCommitCallbacks(execute=False):
            saved = self.client.post(url, {"action": "save", "ticket": result["ticket"], "relative_ms": 23},
                                     content_type="application/json")
        self.assertEqual(saved.json()["delays_ms"], [23, 0])
        self.assertEqual(self.state()["runtime"]["output_delays_ms"], {self.instance: 23, other: 0})
        stale = self.client.post(url, {"action": "save", "ticket": result["ticket"], "relative_ms": 23},
                                 content_type="application/json")
        self.assertEqual(stale.status_code, 409)
        viewer = User.objects.create_user(username="cal-viewer", email="cal-viewer@example.com", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_player"))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_walk_calibration_chirps_one_receiver_five_times_and_corrects_drift(self):
        from django.core.cache import cache
        from core.speaker_calibration import PULSES_MS
        url = reverse("admin:core_player_calibration", args=[self.player.pk])
        others = [str(uuid4()), str(uuid4())]
        self.register([0])
        for instance in others:
            self.register([0], instance=instance)
        ids = [self.instance, *others]
        def command(action, **kwargs):
            response = self.client.post(url, {"action": action, **kwargs}, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()
        session = command("walk_start", outputs=[i + ":0" for i in ids])["session"]
        measurements = []
        delays = [0, 156, -12, 0]
        with patch("core.speaker_calibration.publish_calibration", return_value=True) as publish:
            for idx, (delay, instant) in enumerate(zip(delays, [100.0, 110.0, 120.0, 130.0], strict=True)):
                cache.delete(f"room-speaker-calibration:{self.player.pk}")
                with patch("core.speaker_calibration.time", wraps=__import__("time")) as clock:
                    clock.time.return_value = instant
                    step = command("walk_play", session=session, index=idx)
                slots, quiet = publish.call_args.args[1], publish.call_args.kwargs["quiet"]
                self.assertEqual(len(slots), 1)
                self.assertEqual(slots[0]["instance_id"], ids[idx % 3])
                self.assertEqual(len(slots[0]["times"]), 5)
                self.assertLess(quiet[0], slots[0]["times"][0])
                self.assertGreater(quiet[1], slots[0]["times"][-1])
                measurements.append({
                    "ticket": step["ticket"],
                    "arrivals": [2000 + 10000 * idx + delay + idx + gap for gap in PULSES_MS],
                })
        invalid = [{"ticket": m["ticket"], "arrivals": m["arrivals"][:]} for m in measurements]
        invalid[1]["arrivals"][-1] += 24
        bad = self.client.post(url, {"action": "walk_finish", "session": session, "measurements": invalid},
                               content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        measurements[1]["arrivals"][-1] = None
        report = command("walk_finish", session=session, measurements=measurements)
        self.assertEqual(report["delays_ms"], [156, 0, 168])
        self.assertEqual(self.state()["runtime"]["output_delays_ms"], {})
        with self.captureOnCommitCallbacks(execute=False):
            command("walk_save", ticket=report["ticket"])
        self.assertEqual(self.state()["runtime"]["output_delays_ms"], {ids[0]: 156, ids[1]: 0, ids[2]: 168})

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
            self.assertEqual(response.json(), {"id": self.instance + ":1", "channels": [1]})
            published.assert_called_once()
            self.assertEqual(published.call_args.args[0], self.player.pk)
            self.assertEqual((str(published.call_args.args[1]), published.call_args.args[2]), (self.instance, [1]))
            published.reset_mock()
            for output_id in [foreign, self.instance + ":7", "not-a-uuid:0", self.instance + ":-1", self.instance, ""]:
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

    def test_speaker_test_respects_the_room_mute(self):
        self.register([0])
        self.player.muted = True
        self.player.save(update_fields=["muted"])
        with patch("core.admin.publish_output_test") as published:
            response = self.client.post(
                reverse("admin:core_player_room_test", args=[self.player.pk]),
                {"id": self.instance + ":0"}, content_type="application/json",
            )
        self.assertEqual(response.status_code, 409)
        self.assertIn("Unmute", response.json()["error"])
        published.assert_not_called()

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

    def group(self, revision=0, **body):
        url = reverse("admin:core_player_room_speakers", args=[self.player.pk])
        return self.client.post(url, {"revision": revision, **body}, content_type="application/json")

    def test_grouped_channels_become_one_speaker_for_admins_and_players(self):
        self.register([0, 1, 2, 3])
        ids = [self.instance + f":{channel}" for channel in range(4)]
        self.save(speakers=[{"id": ids[2], "x": .2, "y": .3}])
        with patch("core.player_events.publish_player_changes") as published:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.group(1, group=[ids[2], ids[3]])
            published.assert_called_once_with((self.player.pk,))
        self.assertEqual(response.status_code, 200, response.content)
        admin = response.json()
        self.assertEqual(admin["revision"], 2)
        self.assertEqual(len(admin["speakers"]), 3)
        pair = next(s for s in admin["speakers"] if s["id"] == ids[2])
        self.assertEqual((pair["channels"], pair["name"], pair["x"], pair["y"]), ([2, 3], "Kitchen · Ch 3 + Ch 4", .2, .3))
        self.assertEqual(self.save(2, enabled=True).json()["revision"], 2)  # Already enabled: no change.
        room = self.state()["spatial_room"]
        self.assertIn({"id": ids[3], "x": .2, "y": .3, "group": ids[2]}, room["speakers"])
        self.assertIn({"id": ids[2], "x": .2, "y": .3, "group": ids[2]}, room["speakers"])
        self.assertIn({"id": ids[0], "x": room["speakers"][0]["x"], "y": room["speakers"][0]["y"]}, room["speakers"])

        # Moving the speaker moves every channel; a member is not separately placeable.
        self.assertEqual(self.save(2, speakers=[{"id": ids[3], "x": .9, "y": .9}]).status_code, 409)
        self.assertEqual(self.save(2, speakers=[{"id": ids[2], "x": .6, "y": .7}]).status_code, 200)
        self.assertTrue(all((s["x"], s["y"]) == (.6, .7) for s in self.state()["spatial_room"]["speakers"] if "group" in s))

        # Testing the speaker sounds both channels.
        with patch("core.admin.publish_output_test", return_value=True) as tested:
            body = self.client.post(reverse("admin:core_player_room_test", args=[self.player.pk]),
                                    {"id": ids[2]}, content_type="application/json").json()
        self.assertEqual(body["channels"], [2, 3])
        self.assertEqual(tested.call_args.args[2], [2, 3])

        # Joining another channel extends the group; ungrouping restores single channels in place.
        self.assertEqual(self.group(3, group=[ids[0], ids[2]]).status_code, 200)
        joined = self.client.get(self.url).json()["speakers"]
        self.assertEqual([s["channels"] for s in joined], [[0, 2, 3], [1]])
        response = self.group(4, ungroup=ids[0])
        self.assertEqual(response.status_code, 200, response.content)
        split = response.json()["speakers"]
        self.assertEqual([s["channels"] for s in split], [[0], [1], [2], [3]])
        leader = split[0]
        self.assertTrue(all((s["x"], s["y"]) == (leader["x"], leader["y"]) for s in split if s["id"] != ids[1]))

    def test_grouping_rejects_stale_foreign_and_cross_device_requests(self):
        self.register([0, 1])
        other_device = str(uuid4())
        self.register([0], instance=other_device)
        ids = [self.instance + ":0", self.instance + ":1"]
        self.assertEqual(self.group(5, group=ids).status_code, 409)
        mixed = self.group(group=[ids[0], other_device + ":0"])
        self.assertEqual(mixed.status_code, 400)
        self.assertIn("same computer", mixed.json()["error"])
        self.assertEqual(self.group(group=[ids[0], ids[0]]).status_code, 400)
        self.assertEqual(self.group(group=[ids[0]]).status_code, 400)
        self.assertEqual(self.group().status_code, 400)
        self.assertEqual(self.group(group=ids, ungroup=ids[0]).status_code, 400)
        self.assertEqual(self.group(ungroup=ids[0]).status_code, 400)
        self.assertEqual(self.group(group=[ids[0], self.instance + ":9"]).status_code, 409)
        self.assertEqual(self.client.get(self.url).json()["revision"], 0)
        self.assertEqual(self.group(group=ids).status_code, 200)
        self.assertEqual(self.group(1, ungroup=ids[1]).status_code, 409)
        viewer = User.objects.create_user(username="viewer", email="viewer@example.com", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="view_player"))
        self.client.force_login(viewer)
        self.assertEqual(self.group(1, ungroup=ids[0]).status_code, 403)

    def test_a_group_survives_its_leader_channel_going_away(self):
        self.register([0, 1])
        ids = [self.instance + ":0", self.instance + ":1"]
        self.group(group=ids)
        self.register([1])
        speakers = self.client.get(self.url).json()["speakers"]
        self.assertEqual([(s["id"], s["channels"], s["online"]) for s in speakers], [(ids[0], [1], True)])
        self.save(1, enabled=True)
        self.assertEqual([s["id"] for s in self.state()["spatial_room"]["speakers"]], [ids[1]])

    def test_switched_off_speakers_leave_the_mix_but_stay_testable(self):
        self.register([0, 1, 2, 3])
        ids = [self.instance + f":{channel}" for channel in range(4)]
        self.assertEqual(self.group(group=[ids[2], ids[3]]).status_code, 200)
        with patch("core.player_events.publish_player_changes") as published:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.group(1, turn_off=ids[2])
            published.assert_called_once_with((self.player.pk,))
        self.assertEqual(response.status_code, 200, response.content)
        admin = response.json()
        self.assertEqual(admin["revision"], 2)
        self.assertEqual([(s["id"], s["in_use"]) for s in admin["speakers"]],
                         [(ids[0], True), (ids[1], True), (ids[2], False)])
        self.assertEqual(admin["off"], [ids[2], ids[3]])

        # Players learn about switched-off channels even without the room mix.
        room = self.state()["spatial_room"]
        self.assertFalse(room["enabled"])
        self.assertEqual(room["off"], [ids[2], ids[3]])
        self.save(2, enabled=True)
        room = self.state()["spatial_room"]
        self.assertEqual([s["id"] for s in room["speakers"]], ids[:2])
        self.assertEqual(room["off"], [ids[2], ids[3]])

        with patch("core.admin.publish_output_test", return_value=True) as tested:
            response = self.client.post(reverse("admin:core_player_room_test", args=[self.player.pk]),
                                        {"id": ids[2]}, content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(tested.call_args.args[2], [2, 3])

        # Already off: nothing to save. Back on: back in the mix.
        with self.captureOnCommitCallbacks() as events:
            self.assertEqual(self.group(3, turn_off=ids[2]).json()["revision"], 3)
        self.assertEqual(events, [])
        self.assertEqual(self.group(3, turn_on=ids[2]).json()["revision"], 4)
        room = self.state()["spatial_room"]
        self.assertEqual(room["off"], [])
        self.assertEqual(len(room["speakers"]), 4)

    def test_joining_a_group_takes_its_on_or_off_state(self):
        self.register([0, 1])
        ids = [self.instance + ":0", self.instance + ":1"]
        self.group(turn_off=ids[1])
        self.assertEqual(self.group(1, group=ids).status_code, 200)
        self.assertEqual(self.state()["spatial_room"]["off"], [])
        self.assertEqual(self.group(2, turn_off=ids[0]).status_code, 200)
        self.assertEqual(self.group(3, ungroup=ids[0]).status_code, 200)
        self.assertEqual(self.state()["spatial_room"]["off"], ids)
        for body in ({"turn_off": ids[0], "turn_on": ids[0]}, {"turn_on": 3}, {"turn_on": self.instance + ":7"}):
            with self.subTest(body=body):
                self.assertIn(self.group(4, **body).status_code, (400, 409))
