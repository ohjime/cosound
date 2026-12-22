import json
import secrets
from datetime import timedelta
from unittest.mock import patch

from django.contrib import admin
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Listener, ListenerPresence, Manager, Player, Prediction, Sound, User
from vote.admin import PlayerAdmin
from vote.links import vote_key, vote_url
from vote.models import Vote
from vote.utils import build_vote_context


class VoteLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="host", email="host@example.org")
        manager = Manager.objects.create(user=cls.owner, name="Venue manager")
        cls.player = Player.objects.create(manager=manager, name="Venue")
        cls.sound = Sound.objects.create(title="Rain", file="sounds/rain.wav", published=True, embeddings=[0] * 5)
        cls.private = Sound.objects.create(
            title="Private recording", private_player=cls.player, file="sounds/private.wav",
            art="sound_arts/private.jpg", flavor="Private description",
            published=False, embeddings=[0] * 5,
        )
        cls.player.program.collection.add(cls.sound)
        mix = Prediction.new()
        mix.add_layer(cls.sound.pk, .5)
        mix.add_layer(cls.private.pk, .3)
        cls.player.update(mix)

    @override_settings(OPERATOR_DASHBOARD_ENABLED=True)
    def test_only_manager_gets_the_share_link_on_system(self):
        url = reverse("dashboard:system", args=[self.player.pk])
        path = self.player.program.get_absolute_url()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.owner)
        with patch("dashboard.views.dashboard_version", return_value=1):
            self.assertNotContains(self.client.get(reverse("dashboard:player", args=[self.player.pk])), path)
            for htmx in ("true", "false"):
                page = self.client.get(url, HTTP_HX_REQUEST=htmx)
                self.assertContains(page, f'href="http://testserver{path}"')
                self.assertContains(page, "Copy vote link")
                self.assertNotContains(page, self.player.token)
        self.assertFalse(Vote.objects.exists())

    def test_admin_vote_key_and_nfc_tools_share_the_same_vote_only_key(self):
        panel = PlayerAdmin(Player, admin.site)
        links = panel.vote_urls(self.player)
        self.assertIn("Vote URL", links)
        self.assertIn(f'href="{self.player.program.get_absolute_url()}"', links)
        for html in (panel.token_display(self.player), links):
            self.assertIn(vote_key(self.player), html)
            self.assertNotIn(self.player.token, html)

    @override_settings(ALLOWED_HOSTS=[".example.org"], ROOT_URLCONF="config.urls_admin")
    def test_share_url_uses_the_public_host_and_keeps_the_port(self):
        for prefix in ("admin.", "player.", ""):
            request = RequestFactory().get("/", HTTP_HOST=f"{prefix}example.org:8443", secure=True)
            self.assertEqual(
                vote_url(request, self.player),
                f"https://example.org:8443/vote/?player={vote_key(self.player)}",
            )

    def test_public_link_supports_voting_recent_voters_and_discussion_without_a_receiver_key(self):
        link = self.player.program.get_absolute_url()
        key = vote_key(self.player)
        self.assertNotIn(self.player.token, link)
        self.assertEqual(link, reverse("vote:vote", query={"player": key}))
        submit = reverse("vote:submit_vote", query={"player": key})
        recent = reverse("vote:recent_voters", query={"player": key})
        slug = self.player.program.post.slug
        discussion = reverse("vote:discussion", args=[slug], query={"player": key})
        comment = reverse("vote:create_comment", args=[slug], query={"player": key})
        page = self.client.get(link)
        self.assertContains(page, f'hx-post="{submit}"')
        self.assertContains(page, f'hx-get="{recent}"')
        self.assertContains(page, "Rain")
        self.assertContains(page, "Private recording")
        for hidden in ("private.wav", "private.jpg", "Private description"):
            self.assertNotContains(page, hidden)
        self.assertNotContains(page, self.player.token)
        self.assertFalse(Vote.objects.exists())

        self.client.force_login(self.owner)
        result = self.client.post(submit, {"pleasant": "0"}, HTTP_HX_REQUEST="true")
        self.assertIn("vote-success", json.loads(result["HX-Trigger"]))
        self.assertEqual(Vote.objects.get().player, self.player)
        self.assertContains(self.client.get(recent), "Downvoted")
        self.assertNotContains(self.client.get(discussion), self.player.token)
        redirect = self.client.post(comment, {"body": "Hello"})
        self.assertEqual(redirect.url, f"{link}#local-discussion-{self.player.program_id}")
        self.assertContains(self.client.get(discussion), "Hello")

    def test_layers_returns_room_labels_without_private_assets_and_never_counts_as_a_visit(self):
        post = self.player.program.post
        post.publication_date = None
        post.save(update_fields=["publication_date"])
        self.sound.tags.add("Water")
        url = reverse("vote:layers", query={"player": vote_key(self.player)})
        # One player row, the public sounds with artists, and prefetched tags.
        with self.assertNumQueries(3):
            response = self.client.get(url)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.json(), {"sleeping": False, "layers": [{
            "kind": "layer", "sound_id": self.sound.pk, "sound_gain": .5, "gain": 50,
            "sound_title": "Rain", "sound_artist": "", "artist_url": "", "artwork_url": "",
            "flavor": "", "tags": "Water", "saved": False,
        }, {
            "kind": "layer", "sound_id": self.private.pk, "sound_gain": .3, "gain": 30,
            "sound_title": "Private recording", "sound_artist": "", "artist_url": "",
            "artwork_url": "", "flavor": "", "tags": "Room sound", "saved": False,
        }]})
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).json(), response.json())
        self.assertFalse(Listener.objects.exists())
        listener = Listener.objects.create(user=self.owner)
        listener.collection.add(self.sound, self.private)
        presence = ListenerPresence.objects.create(player=self.player, listener=listener)
        expected = response.json()
        expected["layers"][0]["saved"] = True
        self.assertEqual(self.client.get(url).json(), expected)
        self.assertEqual(ListenerPresence.objects.get().visited_at, presence.visited_at)
        self.assertFalse(Vote.objects.exists())

    def test_card_refresh_keeps_the_voting_link_and_does_not_extend_presence(self):
        self.client.force_login(self.owner)
        listener = Listener.objects.create(user=self.owner)
        presence = ListenerPresence.objects.create(player=self.player, listener=listener)
        query = {"player": vote_key(self.player), "section": "hall", "choice": "0"}
        response = self.client.get(reverse("vote:card", query=query))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, "data-vote-display")
        self.assertContains(response, "section=hall")
        self.assertContains(response, "choice=0")
        self.assertContains(response, "Rain")
        self.assertContains(response, "Private recording")
        self.assertNotContains(response, "private.jpg")
        self.assertNotContains(response, "data-vote-panels")
        self.assertEqual(ListenerPresence.objects.get().visited_at, presence.visited_at)
        self.assertEqual(self.client.get(reverse("vote:card")).status_code, 404)

    def test_layers_is_get_only_and_never_wakes_a_sleeping_player(self):
        url = reverse("vote:layers")
        for params in ({}, {"player": "unknown"}, {"player": vote_key(self.player) + "x"}):
            self.assertEqual(self.client.get(url, params).status_code, 404)
        valid = reverse("vote:layers", query={"player": vote_key(self.player)})
        self.assertEqual(self.client.post(valid).status_code, 405)
        self.player.update(Prediction.new())
        self.assertEqual(self.client.get(valid).json(), {"sleeping": True, "layers": []})
        self.player.refresh_from_db()
        self.assertTrue(self.player.sleeping)
        self.assertFalse(ListenerPresence.objects.exists())

    def pause(self):
        self.player.control_mode = "operator"
        self.player.playing.paused = True
        self.player.save(update_fields=["control_mode", "playing"])

    def test_paused_mix_shows_the_disabled_sleep_card_until_playback_resumes(self):
        query = {"player": vote_key(self.player)}
        self.pause()
        self.player.refresh_from_db()
        self.assertFalse(self.player.sleeping)
        self.assertEqual(len(self.player.playing.layers), 2)
        for route in ("vote", "card"):
            if route == "card":
                self.client.force_login(self.owner)
            response = self.client.get(reverse("vote:" + route), query)
            self.assertContains(response, 'data-player-sleeping="true"')
            self.assertContains(response, "data-wake-disabled disabled")
            self.assertContains(response, "data-sleep-card")
            self.assertContains(response, "Only the manager")
            self.assertNotContains(response, "data-nfc-vote")
            self.assertNotContains(response, "data-vote-reactions")
            self.assertNotContains(response, "data-wake-overlay")
            self.assertEqual(response.context["layers"], [])
            self.assertNotContains(response, self.private.title)
        state = self.client.get(reverse("vote:layers"), query).json()
        self.assertEqual(state, {"sleeping": True, "wake_disabled": True, "layers": []})
        self.assertFalse(ListenerPresence.objects.exists())

        self.player.playing.paused = False
        self.player.save(update_fields=["playing"])
        state = self.client.get(reverse("vote:layers"), query).json()
        self.assertNotIn("wake_disabled", state)
        self.assertFalse(state["sleeping"])
        self.assertEqual([layer["sound_id"] for layer in state["layers"]], [self.sound.pk, self.private.pk])
        card = self.client.get(reverse("vote:card"), query)
        self.assertContains(card, "data-submit-vote")
        self.assertNotContains(card, "data-sleep-card")
        self.assertContains(card, self.private.title)

    def test_pause_is_not_a_hold_and_survives_expiry_or_algorithm_control(self):
        query = {"player": vote_key(self.player)}
        self.pause()
        now = timezone.now()
        for mode, until in (("operator", now + timedelta(minutes=1)), ("operator", now - timedelta(minutes=1)), ("algorithm", None)):
            with self.subTest(mode=mode, until=until):
                Player.objects.filter(pk=self.player.pk).update(control_mode=mode, control_hold_until=until)
                state = self.client.get(reverse("vote:layers"), query).json()
                self.assertEqual(state, {"sleeping": True, "wake_disabled": True, "layers": []})
                response = self.client.post(
                    reverse("vote:submit_vote", query=query), {"activation": "1"}, HTTP_HX_REQUEST="true",
                )
                self.assertTrue(json.loads(response["HX-Trigger"])["player-activation-unavailable"]["disabled"])

    def test_only_default_heading_can_be_hidden_when_the_paused_card_is_swapped_in(self):
        self.pause()
        url = self.player.program.get_absolute_url()
        self.assertContains(self.client.get(url), "data-vote-default-heading")
        post = self.player.program.post
        post.vote_heading_text = "Welcome to the garden"
        post.save(update_fields=["vote_heading_text"])
        response = self.client.get(url)
        self.assertContains(response, "Welcome to the garden")
        self.assertNotContains(response, "data-vote-default-heading")

    def test_stale_vote_and_wake_cannot_bypass_a_pause_or_create_a_guest(self):
        url = reverse("vote:submit_vote", query={"player": vote_key(self.player)})

        def pause_before_lock(request):
            context = build_vote_context(request)
            self.assertFalse(context["sleeping"])
            self.pause()
            return context

        with patch("vote.views.Algorithm.awaken") as awaken, patch("vote.views._authenticate_anonymously") as guest:
            with patch("vote.views.build_vote_context", side_effect=pause_before_lock):
                wake = self.client.post(url, {"activation": "1", "anonymous": "1"}, HTTP_HX_REQUEST="true")
            signed_out = self.client.post(url, {"pleasant": "1"}, HTTP_HX_REQUEST="true")
            self.client.force_login(self.owner)
            vote = self.client.post(url, {"pleasant": "0"}, HTTP_HX_REQUEST="true")
            for response in (wake, signed_out, vote):
                detail = json.loads(response["HX-Trigger"])["player-activation-unavailable"]
                self.assertTrue(detail["disabled"])
                self.assertIn("paused", detail["message"])
                self.assertNotIn(self.private.title, response["HX-Trigger"])
                self.assertEqual(response.content, b"")
            guest.assert_not_called()
            awaken.assert_not_called()
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertFalse(Vote.objects.exists())

    def test_pause_during_activation_handoff_does_not_return_an_active_card(self):
        self.client.force_login(self.owner)
        url = reverse("vote:submit_vote", query={"player": vote_key(self.player)})

        def pause_during_prediction(**kwargs):
            self.pause()
            return 1

        with patch("vote.views.Algorithm.configured_predictor") as predictor:
            predictor.return_value.call.side_effect = pause_during_prediction
            response = self.client.post(url, {"activation": "1"}, HTTP_HX_REQUEST="true")
        self.assertTrue(json.loads(response["HX-Trigger"])["player-activation-unavailable"]["disabled"])
        self.assertNotIn("HX-Retarget", response)
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertFalse(Vote.objects.exists())

    def test_now_playing_private_title_is_scoped_to_this_room_and_current_mix(self):
        query = {"player": vote_key(self.player)}
        layer_url = reverse("vote:layers")
        initial = self.client.get(layer_url, query).json()
        self.assertEqual([x["sound_title"] for x in initial["layers"]], ["Rain", self.private.title])
        # Even a stale reference to another venue's private sound cannot
        # reveal it through that venue's independently signed link.
        other = Player.objects.create(manager=self.player.manager, name="Other venue")
        Player.objects.filter(pk=other.pk).update(playing=self.player.playing, sleeping=False)
        other_state = self.client.get(layer_url, {"player": vote_key(other)}).json()
        self.assertEqual([x["sound_title"] for x in other_state["layers"]], ["Rain"])
        mix = Prediction.new()
        mix.add_layer(self.sound.pk, .7)
        self.player.update(mix)
        latest = self.client.get(layer_url, query).json()
        self.assertEqual([x["sound_title"] for x in latest["layers"]], ["Rain"])
        self.assertEqual(latest["layers"][0]["gain"], 70)
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertFalse(Vote.objects.exists())

    def test_signed_key_does_not_bypass_publication_checks(self):
        post = self.player.program.post
        post.publication_date = None
        post.save(update_fields=["publication_date"])
        params = {"player": vote_key(self.player)}
        for route in ("recent_voters", "discussion", "create_comment"):
            url = reverse(f"vote:{route}", args=[] if route == "recent_voters" else [post.slug], query=params)
            request = self.client.post if route == "create_comment" else self.client.get
            self.assertEqual(request(url).status_code, 404)

    def test_changed_player_signature_and_rotated_vote_key_are_rejected(self):
        other = Player.objects.create(manager=self.player.manager, name="Another venue")
        key = vote_key(self.player)
        _, signature = key.split(".")
        self.client.force_login(self.owner)
        for invalid in (
            f"{other.pk}.{signature}", f"{2**63}.{signature}", f"{self.player.pk}.{'0' * 64}",
            key + "x", key[:-1], "0" * 5000,
        ):
            params = {"player": invalid}
            self.assertIsNone(self.client.get(reverse("vote:vote"), params).context["player"])
            self.assertEqual(self.client.get(reverse("vote:recent_voters"), params).status_code, 404)
            self.client.post(reverse("vote:submit_vote", query=params), {"pleasant": "1"}, HTTP_HX_REQUEST="true")
        self.assertFalse(Vote.objects.exists())
        self.player.token = secrets.token_hex(32)
        self.player.save(update_fields=["token"])
        self.assertNotEqual(key, vote_key(self.player))
        self.assertIsNone(self.client.get(reverse("vote:vote"), {"player": key}).context["player"])
        self.assertEqual(self.client.get(reverse("vote:layers"), {"player": key}).status_code, 404)
        stale = self.client.post(
            reverse("vote:submit_vote", query={"player": key}), {"activation": "1"}, HTTP_HX_REQUEST="true",
        )
        self.assertEqual(set(json.loads(stale["HX-Trigger"])), {"player-activation-unavailable"})
        self.assertEqual(stale.content, b"")
