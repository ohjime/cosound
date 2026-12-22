import re
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser, Permission
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Artist, Comment, Listener, ListenerPresence, Manager, Player, Prediction, Sound,
    SpatialRoom, SpatialSpeaker, User,
)
from core.spatial_room import ReceiverPresence, register_outputs
from vote.models import Vote
from .events import notify_dashboard
from .permissions import can_operate, operable_players


@override_settings(OPERATOR_DASHBOARD_ENABLED=True, STORAGES={
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}, MEDIA_URL="/media/")
class DashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = User.objects.create_user(username="A", email="a@example.org")
        cls.other = User.objects.create_user(username="B", email="b@example.org")
        cls.player = Player.objects.create(
            manager=Manager.objects.create(user=cls.manager, name="Venue"), name="Hall",
        )
        cls.private = Player.objects.create(
            manager=Manager.objects.create(user=cls.other, name="Other"), name="Loft",
        )
        cls.sound = Sound.objects.create(
            title="Rain", artist=Artist.objects.create(name="Composer"),
            art="art/rain.png", file="sounds/rain.flac", embeddings=[0] * 5, published=True,
        )
        cls.other_sound = Sound.objects.create(
            title="River", artist_legacy="Old credit", embeddings=[0] * 5, published=True,
        )
        mix = Prediction.new()
        mix.add_layer(cls.other_sound.pk, 0.22)
        mix.add_layer(cls.sound.pk, 0.67)
        cls.player.update(mix)
        cls.urls = {
            route: reverse(f"dashboard:{route}", kwargs={"player_id": cls.player.pk})
            for route in ("player", "state", "playing", "discussion", "system", "library")
        }
        cls.index = reverse("dashboard:index")
        cls.login = reverse("dashboard:login")

    def setUp(self):
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=100))
        self.client.force_login(self.manager)

    def test_anonymous_gate_only_for_full_page_visits(self):
        self.client.logout()
        for url in (self.index, self.urls["player"]):
            response = self.client.get(url)
            self.assertContains(response, 'name="email"')
            self.assertNotContains(response, self.manager.email)
            self.assertNotContains(response, self.player.name)
            self.assertNotContains(response, 'data-dashboard')
            self.assertNotContains(response, f'hx-get="{reverse("login:login_modal")}"')
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 404)
            self.assertEqual(self.client.get(url, HTTP_ACCEPT="application/json, text/plain, */*").status_code, 404)
        for route, url in self.urls.items():
            if route != "player":
                self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 404)
            self.assertEqual(self.client.get(url, HTTP_ACCEPT="application/json").status_code, 404)
        self.assertRedirects(self.client.get(self.login, {"next": self.player.pk}), self.urls["player"])
        self.assertRedirects(self.client.get(self.login, {"next": "//example.org"}), self.index)

    @override_settings(OPERATOR_DASHBOARD_ENABLED=False)
    def test_disabled_even_before_auth(self):
        for _ in range(2):
            for url in [self.login, self.index, *self.urls.values()]:
                self.assertEqual(self.client.get(url).status_code, 404)
            self.client.logout()

    def test_index_and_direct_lookup_agree_for_managers(self):
        response = self.client.get(self.index)
        self.assertContains(response, self.urls["player"])
        self.assertNotContains(response, self.private.name)
        self.assertNotContains(response, self.player.token)
        self.client.force_login(self.other)
        for route, url in self.urls.items():
            if route == "player":
                response = self.client.get(url)
                self.assertContains(response, 'name="email"')
                self.assertContains(response, f"<strong>{self.other.username}</strong>")
                self.assertNotContains(response, self.other.email)
                self.assertNotContains(response, self.manager.email)
            else:
                self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.get(url, HTTP_HX_REQUEST="true").status_code, 404)

    def test_only_the_active_manager_user_operates(self):
        def check(user, allowed):
            self.assertEqual(can_operate(user, self.player), allowed)
            self.assertEqual(operable_players(user).filter(pk=self.player.pk).exists(), allowed)

        check(AnonymousUser(), False)
        check(self.manager, True)
        check(self.other, False)
        # Admin rights do not grant another manager's player.
        staff = User.objects.create_user(username="c", email="c@example.org", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="core", codename="change_player"))
        staff = User.objects.get(pk=staff.pk)
        check(staff, False)
        staff.is_superuser = True
        check(staff, False)
        staff.save()
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.urls["state"]).status_code, 404)
        self.manager.is_active = False
        check(self.manager, False)

    def test_sleep_card_uses_program_minimum_on_page_and_playing_tab(self):
        self.player.update(Prediction.new())
        program = self.player.program
        program.algorithm_min_layers = 3
        program.save(update_fields=["algorithm_min_layers"])

        for route in ("player", "playing"):
            with self.subTest(route=route):
                headers = {"HX-Request": "true"} if route == "playing" else {}
                response = self.client.get(self.urls[route], headers=headers)
                self.assertContains(response, "data-sleep-mark", count=3)
                self.assertContains(response, "bg-[#392b4d]")
                self.assertContains(response, "Sleeping")
                self.assertContains(response, "Mr. Sleepy Head")
                self.assertContains(response, "data-wake-overlay")

    def test_shell_and_htmx_have_no_vote_or_discussion_writes(self):
        Comment.objects.create(user=self.other, post=self.player.program.post, body="Heard <rain>")
        Comment.objects.create(user=self.manager, post=self.private.program.post, body="Private post")
        for route in ("player", "playing", "discussion", "system", "library"):
            response = self.client.get(self.urls[route], HTTP_HX_REQUEST="false" if route == "player" else "true")
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, self.player.token)
            self.assertNotContains(response, "Private post")
            # Only the shared Explore card has library actions. Discussion
            # remains read-only and a visit never activates the player.
            allowed = set()
            if route in ("player", "playing"):
                allowed.add(reverse("library:keep_sound"))
            self.assertLessEqual(set(re.findall(r'hx-post="([^"]+)"', response.content.decode())), allowed)
            self.assertNotContains(response, "data-vote-")
            self.assertNotContains(response, "data-player-activation")
            self.assertIn("no-store", response["Cache-Control"])
            if route in ("player", "playing", "discussion"):
                self.assertContains(response, "Heard &lt;rain&gt;")
            if route in ("player", "playing"):
                header = response.content.decode().split("data-room-card", 1)[0]
                self.assertNotIn("data-post-announcer", header)
                self.assertNotIn("Playing now", header)
                self.assertContains(response, 'aria-label="Manual control"')
                self.assertContains(response, "Algorithmic control on")
                markup = response.content.decode()
                self.assertLess(markup.index("data-player-name"), markup.index("data-toolbar"))
                self.assertLess(markup.index("data-toolbar"), markup.index("data-room-card"))
                self.assertContains(response, "data-core-card")
                # Sleep uses the same Wake up dock as Vote.
                self.assertContains(response, "data-sleep-card")
                self.assertContains(response, "data-sleep-transport")
                self.assertContains(response, 'data-action="activate"')
                self.assertNotContains(response, "Loading mix")
                self.assertContains(response, 'id="library-master"', count=1)
                self.assertContains(response, 'aria-label="Raise all Sounds"', count=1)
                self.assertContains(response, 'aria-label="Lower all Sounds"', count=1)
                self.assertContains(response, "togglePlayback()", count=1)
                self.assertContains(response, 'id="description-tab"')
                self.assertContains(response, 'id="discussion-tab"')
                self.assertContains(response, "data-post-editor")
                self.assertLess(markup.index("description-tab"), markup.index("discussion-tab"))
                for removed in ("data-current-track-status", "data-receiver-details", "data-transport",
                                "data-share-vote", "data-hold-actions", "Save this Cosound", "data-save-dialog",
                                'id="receivers-tab"', 'id="mixes-tab"'):
                    self.assertNotContains(response, removed)
            if route == "system":
                for control in ("data-transport", "data-receiver-details", "data-hold-actions", "data-share-vote"):
                    self.assertContains(response, control)
            if route == "library":
                for control in ("data-receiver-details", "data-save-dialog", "Save current mix"):
                    self.assertContains(response, control)
            if route == "player":
                self.assertContains(response, 'data-dashboard-tab="playing"')
                self.assertContains(response, "data-receiver-status")
                self.assertContains(response, self.urls["state"])
                self.assertContains(response, 'data-socket-url="/ws/dashboard/players/')
            else:
                self.assertNotContains(response, "<!DOCTYPE")
            self.assertEqual(self.client.post(self.urls[route]).status_code, 405)
        self.assertFalse(Vote.objects.exists())
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertEqual(Comment.objects.count(), 2)

    def test_discussion_pages_have_only_read_actions(self):
        for index in range(11):
            user = User.objects.create_user(username=f"c{index}", email=f"c{index}@example.org")
            Comment.objects.create(user=user, post=self.player.program.post, body=f"Message {index}")
        response = self.client.get(self.urls["discussion"], {"page": 2})
        self.assertContains(response, "Message 0")
        self.assertNotContains(response, "Message 10")
        self.assertContains(response, f'{self.urls["discussion"]}?page=1')
        self.assertNotContains(response, "<form")

    def test_state_allow_list_timeline_groups_and_motion(self):
        self.sound.tags.add("Forest")
        Sound.objects.filter(pk=self.sound.pk).update(flavor="A summer shower")
        Listener.objects.create(user=self.manager).collection.add(self.sound)
        Listener.objects.create(user=self.other).collection.add(self.other_sound)
        now = timezone.now()
        leader = SpatialSpeaker.objects.create(
            player=self.player, channel=0, instance_id=uuid4(), last_seen=now,
            x=0.3, y=0.1, name="North",
        )
        SpatialSpeaker.objects.create(
            player=self.player, channel=1, instance_id=leader.instance_id, last_seen=now,
            x=0.1, y=0.8, name="North", group_leader=leader,
        )
        SpatialSpeaker.objects.create(
            player=self.player, channel=2, instance_id=uuid4(), last_seen=now - timedelta(seconds=91),
            x=0.75, y=0.1, name="South", in_use=False,
        )
        key = str(self.sound.pk)
        path = {"mode": "shuffle", "seed": 4, "seconds": 6}
        SpatialRoom.objects.create(
            player=self.player, track_positions={key: {"x": 0.12, "y": 0.85}},
            track_motion_starts={key: 1001}, track_motion_overrides={key: path},
        )
        response = self.client.get(self.urls["state"])
        self.assertNotContains(response, self.player.token)
        self.assertNotContains(response, "sounds/rain.flac")
        self.assertIn("no-store", response["Cache-Control"])
        snapshot = response.json()
        self.assertEqual(set(snapshot), {"player", "playback_sync", "sleeping", "mix", "version", "server_time", "room"})
        self.assertEqual(snapshot["version"], 100)
        self.assertEqual(snapshot["player"], {
            "id": self.player.pk, "name": "Hall", "control_mode": "algorithm",
            "control_hold_until": None, "algorithm_enabled": True,
            "can_resume": False, "muted": False, "mix_transition_seconds": 8.0,
            "editing_empty": False, "incoming_track_seconds": 12.0,
        })
        self.assertEqual(snapshot["playback_sync"], {
            k: self.player.playback_sync[k] for k in ("revision", "fade_seconds", "effective_at")
        })
        self.assertEqual(snapshot["mix"], [
            {"sound_id": self.other_sound.pk, "title": "River", "gain": 0.22,
             "artist": "Old credit", "artwork_url": "", "flavor": "", "tags": "Unknown",
             "published": True, "saved": False, "editable": False},
            {"sound_id": self.sound.pk, "title": "Rain", "gain": 0.67,
             "artist": "Composer", "artwork_url": "/media/art/rain.png",
             "flavor": "A summer shower", "tags": "Forest", "published": True, "saved": True,
             "editable": False},
        ])
        room = snapshot["room"]
        group, stale = room["speakers"]
        self.assertEqual(group["channels"], [0, 1])
        self.assertEqual(group["group"], leader.output_id)
        self.assertTrue(group["online"])
        self.assertEqual(group["last_seen"], now.timestamp())
        self.assertFalse(stale["online"])
        self.assertFalse(stale["in_use"])
        self.assertEqual(room["tracks"][1]["behavior"], {**path, "start_at": 1001})
        self.assertEqual(room["tracks"][1]["y"], 0.85)
        self.assertFalse(snapshot["sleeping"])
        self.player.update(Prediction.new())
        sleeping = self.client.get(self.urls["state"]).json()
        self.assertTrue(sleeping["sleeping"])
        self.assertEqual(sleeping["mix"], [])

    @patch("dashboard.events._publish")
    def test_dashboard_commit_and_rollback(self, publish):
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                notify_dashboard(self.player.pk, "room")
                publish.assert_not_called()
            with transaction.atomic():
                notify_dashboard(self.player.pk, "discarded")
                transaction.set_rollback(True)
            with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
                notify_dashboard(self.player.pk, "disabled")
        publish.assert_called_once_with(self.player.pk, "room")

    @patch("core.player_events._send_player_changes")
    @patch("dashboard.events._publish")
    def test_steady_presence_heartbeats_do_not_fan_out(self, publish, receivers):
        heartbeat = ReceiverPresence(instance_id=uuid4(), name="Test", channels=[0, 1])
        with self.captureOnCommitCallbacks(execute=True):
            register_outputs(self.player.pk, heartbeat)
            for _ in range(5):
                register_outputs(self.player.pk, heartbeat)
        publish.assert_called_once_with(self.player.pk, "player")
        receivers.assert_awaited_once()
        heartbeat.channels = []
        with self.captureOnCommitCallbacks(execute=True):
            register_outputs(self.player.pk, heartbeat)
        self.assertEqual(publish.call_count, 2)
