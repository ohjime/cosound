import json
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch
from datetime import timedelta

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Listener, ListenerPresence, Manager, Player, Prediction, Sound, User
from core.predict import _predict_for_player
from core.prediction.live import _listener_evidence
from vote.links import vote_key
from vote.models import Vote
from vote.utils import build_vote_context


class VoteButtonParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.buttons = []
        self.core_cards = 0
        self.vote_cards = 0
        self.vote_layers = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-core-card" in attrs:
            self.core_cards += 1
        if "data-vote-card" in attrs:
            self.vote_cards += 1
        if "data-vote-action-layer" in attrs:
            self.vote_layers += 1
        if tag == "button" and "data-nfc-vote" in attrs:
            self.buttons.append(attrs)


class NFCVoteFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = User.objects.create_user(
            username="nfc-manager", email="nfc-manager@example.com"
        )
        manager = Manager.objects.create(user=owner, name="Venue manager")
        cls.player = Player.objects.create(
            manager=manager, name="Listening room", playing=Prediction.new()
        )
        cls.user = User.objects.create_user(
            username="nfc-listener", email="nfc-listener@example.com"
        )
        cls.listener = Listener.objects.create(user=cls.user)
        cls.favorite = Sound.objects.create(
            published=True,
            title="Listener's rain", file="sounds/favorite.wav", embeddings=[0.0] * 5
        )
        cls.venue_sound = Sound.objects.create(
            published=True,
            title="Venue rain", file="sounds/venue.wav", embeddings=[0.0] * 5
        )
        cls.favorite.tags.add("rain")
        cls.venue_sound.tags.add("rain")
        cls.listener.collection.add(cls.favorite)
        cls.player.program.collection.add(cls.venue_sound)

    def params(self, choice="1"):
        return {
            "player": self.player.token,
            "choice": choice,
            "section": "East wall & garden / entrée",
        }

    def vote_url(self, choice="1"):
        return reverse("vote:submit_vote") + "?" + urlencode(self.params(choice))

    def page_button(self, response):
        self.assertEqual(response.status_code, 200)
        buttons = VoteButtonParser(response.content.decode()).buttons
        self.assertGreaterEqual(len(buttons), 1)
        return buttons[0]

    def page_buttons(self, response):
        self.assertEqual(response.status_code, 200)
        return VoteButtonParser(response.content.decode()).buttons

    def assert_active_card(self, response, choice="1"):
        self.assertEqual(response["HX-Retarget"], "[data-vote-display] > #deck")
        self.assertEqual(response["HX-Reswap"], "innerHTML")
        event = json.loads(response["HX-Trigger"])["player-activated"]
        self.assertEqual(event["seconds_left"], 0)
        self.assertEqual([s["sound_id"] for s in event["layers"]], [self.venue_sound.pk])
        self.assertContains(response, "data-vote-reactions")
        self.assertNotContains(response, "data-sleep-card")
        self.assertNotContains(response, self.player.token)
        button = self.page_button(response)
        self.assertIn("data-submit-vote", button)
        self.assertNotIn("disabled", button)
        self.assertEqual(
            parse_qs(urlsplit(button["hx-post"]).query),
            {"player": [vote_key(self.player)], "choice": [choice], "section": [self.params()["section"]]},
        )
        return button

    def test_nfc_choices_render_enabled_buttons_even_before_playback_starts(self):
        for choice in ("0", "1"):
            with self.subTest(choice=choice):
                response = self.client.get(reverse("vote:vote"), self.params(choice))
                buttons = self.page_buttons(response)
                self.assertEqual(len(buttons), 2)
                for button in buttons:
                    self.assertNotIn("disabled", button)
                    self.assertEqual(button["type"], "button")
                    self.assertEqual(button["hx-swap"], "none")
                    self.assertEqual(urlsplit(button["hx-post"]).path, reverse("vote:submit_vote"))
                    self.assertEqual(
                        parse_qs(urlsplit(button["hx-post"]).query),
                        {key: [value] for key, value in self.params(choice).items()},
                    )
                self.assertEqual(buttons[0]["hx-vals"], '{"activation":"1"}')
                self.assertEqual(
                    buttons[1]["hx-vals"], '{"activation":"1","anonymous":"1"}'
                )
        self.assertFalse(Vote.objects.exists())

    def test_sleeping_action_is_an_activation_card_without_layer_chrome(self):
        response = self.client.get(reverse("vote:vote"), self.params())
        html = response.content.decode()
        page = VoteButtonParser(html)

        self.assertEqual(page.core_cards, 1)
        self.assertEqual(page.vote_cards, 1)
        self.assertEqual(page.vote_layers, 0)
        self.assertIn("data-player-activation-card", html)
        self.assertIn("data-player-activation-layer", html)
        self.assertNotIn("data-vote-action-card", html)
        self.assertNotIn("voteCardVisible", html)
        self.assertNotIn("$dispatch('card:remove')", html)
        self.assertIn("This room is resting.", html)
        self.assertNotIn("Tap the green card to vote", html)
        self.assertIn('id="vote-card-header"', html)
        self.assertNotIn('aria-label="Close card"', html)
        self.assertEqual(len(page.buttons), 2)

    def test_tab_navigation_keeps_the_nfc_action_without_casting_a_vote(self):
        self.client.force_login(self.user)
        for name in ("vote", "vote_initial", "vote_tab"):
            with self.subTest(route=name):
                response = self.client.get(
                    reverse(f"vote:{name}"), self.params(), HTTP_HX_REQUEST="true"
                )
                layers_url = reverse("vote:layers", query={"player": vote_key(self.player)})
                self.assertContains(response, layers_url)
                button = self.page_button(response)
                self.assertEqual(button["hx-post"], self.vote_url())
                self.assertEqual(button["hx-vals"], '{"activation":"1"}')
        self.client.get(reverse("vote:about"), self.params(), HTTP_HX_REQUEST="true")
        self.assertFalse(Vote.objects.exists())

    def test_visiting_tag_registers_authenticated_listener_without_a_vote(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("vote:vote"), self.params())
        self.assertEqual(response.status_code, 200)
        presence = ListenerPresence.objects.get(
            player=self.player, listener=self.listener
        )
        active_ids, evidence, _ = _listener_evidence(
            self.player, self.player.program, timezone.now()
        )
        self.assertEqual(active_ids, [self.listener.pk])
        self.assertEqual(len(evidence), 1)
        self.assertFalse(Vote.objects.exists())

        ListenerPresence.objects.filter(pk=presence.pk).update(
            visited_at=timezone.now() - timedelta(minutes=6)
        )
        active_ids, _, _ = _listener_evidence(
            self.player, self.player.program, timezone.now()
        )
        self.assertEqual(active_ids, [])

    def test_active_tag_starts_on_playback_with_a_vote_action(self):
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk)
        self.player.update(playing)
        response = self.client.get(reverse("vote:vote"), self.params())
        html = response.content.decode()
        self.assertIn("data-vote-reactions", html)
        self.assertIn("data-submit-vote", html)
        self.assertNotIn("data-vote-prompt-card", html)
        self.assertEqual(VoteButtonParser(html).core_cards, 1)

    def test_player_only_check_in_url_can_open_and_submit_a_vote(self):
        self.client.force_login(self.user)
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk)
        self.player.update(playing)
        params = {"player": self.player.token}
        page = self.client.get(reverse("vote:vote"), params)
        html = page.content.decode()
        self.assertIn('data-vote-choice="1"', html)
        self.assertIn('data-submit-vote', html)
        self.assertIn(':disabled="secondsLeft > 0 || playerSleeping"', html)
        response = self.client.post(
            reverse("vote:submit_vote") + "?" + urlencode(params),
            {"pleasant": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertIn("vote-success", json.loads(response["HX-Trigger"]))
        self.assertEqual(Vote.objects.count(), 1)

    def test_missing_invalid_or_unknown_nfc_target_has_no_vote_button(self):
        cases = [
            {"player": "unknown", "choice": "1"},
            {"choice": "1"},
        ]
        for params in cases:
            with self.subTest(params=params):
                response = self.client.get(reverse("vote:vote"), params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(VoteButtonParser(response.content.decode()).buttons, [])
                self.assertNotIn("data-vote-action-layer", response.content.decode())
        self.assertFalse(Vote.objects.exists())

    def test_sleeping_manual_room_has_no_public_wake_action_on_pages_or_swaps(self):
        query = {"player": vote_key(self.player)}
        deadline = timezone.now() + timedelta(minutes=5)
        for route, until in (("vote", None), ("vote_initial", deadline), ("vote_tab", deadline)):
            with self.subTest(route=route):
                Player.objects.filter(pk=self.player.pk).update(control_mode="operator", control_hold_until=until)
                if route == "vote_tab":
                    self.client.force_login(self.user)
                headers = {} if route == "vote" else {"HX-Request": "true"}
                page = self.client.get(reverse(f"vote:{route}"), query, headers=headers)
                self.assertTrue(page.context["wake_disabled"])
                self.assertContains(page, "data-wake-disabled disabled")
                self.assertContains(page, "Manual control is on. Only the manager can wake this room.")
                self.assertNotContains(page, "data-nfc-vote")
                self.assertNotContains(page, "activation-options")
                self.assertNotContains(page, "data-wake-overlay")
                state = self.client.get(reverse("vote:layers"), query)
                self.assertEqual(state.json(), {"sleeping": True, "layers": [], "wake_disabled": True})

    def test_stale_wake_and_vote_recheck_manual_control_before_sign_in(self):
        url = reverse("vote:submit_vote", query={"player": vote_key(self.player)})

        def manager_stops_room(request):
            context = build_vote_context(request)
            self.assertFalse(context["wake_disabled"])
            # Simulate the manager taking control between link resolution
            # and the vote handler locking and rereading the player.
            Player.objects.filter(pk=self.player.pk).update(control_mode="operator")
            return context

        with patch("vote.views.Algorithm.awaken") as awaken, patch("vote.views._authenticate_anonymously") as guest:
            with patch("vote.views.build_vote_context", side_effect=manager_stops_room):
                first = self.client.post(url, {"activation": "1", "anonymous": "1"}, HTTP_HX_REQUEST="true")
            gated = self.client.post(url, {"activation": "1"}, HTTP_HX_REQUEST="true")
            self.client.force_login(self.user)
            stale_vote = self.client.post(url, {"pleasant": "1"}, HTTP_HX_REQUEST="true")
            for response in (first, gated, stale_vote):
                event = json.loads(response["HX-Trigger"])
                self.assertTrue(event["player-activation-unavailable"]["disabled"])
                self.assertEqual(response.content, b"")
                self.assertNotIn("HX-Retarget", response)
            guest.assert_not_called()
            awaken.assert_not_called()
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertFalse(Vote.objects.exists())
        self.player.refresh_from_db()
        self.assertTrue(self.player.sleeping)

    def test_manager_can_also_take_control_during_the_predictor_handoff(self):
        self.client.force_login(self.user)
        url = reverse("vote:submit_vote", query={"player": vote_key(self.player)})

        def take_control(player_id, **kwargs):
            Player.objects.filter(pk=player_id).update(control_mode="operator")
            return 0

        with patch("vote.views.Algorithm.configured_predictor") as policy:
            policy.return_value.call.side_effect = take_control
            response = self.client.post(url, {"activation": "1"}, HTTP_HX_REQUEST="true")
        self.assertTrue(json.loads(response["HX-Trigger"])["player-activation-unavailable"]["disabled"])
        self.assertFalse(ListenerPresence.objects.exists())
        self.assertFalse(Vote.objects.exists())

    def test_hold_expiry_reenables_wake_without_a_read_releasing_control(self):
        query = {"player": vote_key(self.player)}
        self.client.force_login(self.user)
        Player.objects.filter(pk=self.player.pk).update(
            control_mode="operator", control_hold_until=timezone.now() - timedelta(seconds=1),
        )
        page = self.client.get(reverse("vote:vote"), query)
        self.assertFalse(page.context["wake_disabled"])
        self.assertContains(page, "data-activation-authenticated")
        self.assertEqual(self.client.get(reverse("vote:layers"), query).json(), {"sleeping": True, "layers": []})
        self.player.refresh_from_db()
        self.assertEqual(self.player.control_mode, "operator")
        with patch.object(Player, "announce"):
            response = self.client.post(
                reverse("vote:submit_vote", query=query), {"activation": "1"}, HTTP_HX_REQUEST="true",
            )
        self.assertIn("player-activated", json.loads(response["HX-Trigger"]))
        self.player.refresh_from_db()
        self.assertEqual(self.player.control_mode, "algorithm")
        self.assertFalse(self.player.sleeping)
        self.assertFalse(Vote.objects.exists())

    def test_manual_control_keeps_voting_enabled_while_playing(self):
        query = {"player": vote_key(self.player)}
        self.client.force_login(self.user)
        self.player.control_mode = "operator"
        self.player.playing.add_layer(self.venue_sound.pk)
        self.player.save(update_fields=["control_mode", "playing"])
        page = self.client.get(reverse("vote:vote"), query)
        self.assertFalse(page.context["wake_disabled"])
        self.assertContains(page, "data-submit-vote")
        self.assertNotIn("wake_disabled", self.client.get(reverse("vote:layers"), query).json())
        response = self.client.post(
            reverse("vote:submit_vote", query=query), {"pleasant": "1"}, HTTP_HX_REQUEST="true",
        )
        self.assertIn("vote-success", json.loads(response["HX-Trigger"]))
        self.assertEqual(Vote.objects.get().player, self.player)
        self.player.refresh_from_db()
        self.assertEqual(self.player.control_mode, "operator")

    def test_each_choice_activates_empty_playback_without_recording_a_vote(self):
        self.client.force_login(self.user)
        for choice in ("0", "1"):
            with self.subTest(choice=choice):
                self.player.update(Prediction.new())
                with patch.object(Player, "announce"):
                    response = self.client.post(
                        self.vote_url(choice),
                        {"activation": "1"},
                        HTTP_HX_REQUEST="true",
                    )
                self.assertEqual(response.status_code, 200)
                self.assert_active_card(response, choice)
                self.assertFalse(Vote.objects.exists())
                self.player.refresh_from_db()
                self.assertFalse(self.player.sleeping)
                self.assertEqual(
                    [layer.sound_id for layer in self.player.playing.layers],
                    [self.venue_sound.pk],
                )
                self.assertEqual(list(self.listener.collection.all()), [self.favorite])
                self.assertEqual(list(self.player.program.collection.all()), [self.venue_sound])

    def test_anonymous_activation_authenticates_and_starts_playback(self):
        with patch.object(Player, "announce"):
            response = self.client.post(
                self.vote_url(),
                {"activation": "1", "anonymous": "1"},
                HTTP_HX_REQUEST="true",
            )

        self.assertEqual(response.status_code, 200)
        self.assert_active_card(response)
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertTrue(response.wsgi_request.user.email.endswith("@anon.cosound.ca"))
        self.assertFalse(Vote.objects.exists())
        self.player.refresh_from_db()
        self.assertFalse(self.player.sleeping)

    def test_active_guest_can_vote_anonymously_without_entering_activation(self):
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk, gain=0.5)
        self.player.update(playing)

        response = self.client.post(
            self.vote_url("0"),
            {"anonymous": "1"},
            HTTP_HX_REQUEST="true",
        )

        trigger = json.loads(response["HX-Trigger"])
        self.assertEqual(set(trigger["vote-success"]), {"seconds_left"})
        self.assertNotIn("player-activated", trigger)
        self.assertTrue(response.wsgi_request.user.is_authenticated)
        self.assertTrue(response.wsgi_request.user.email.endswith("@anon.cosound.ca"))
        vote = Vote.objects.get()
        self.assertEqual(vote.pleasant, 0)
        self.assertEqual(vote.section, self.params("0")["section"])
        self.player.refresh_from_db()
        self.assertFalse(self.player.sleeping)
        self.assertEqual(
            [layer.sound_id for layer in self.player.playing.layers],
            [self.venue_sound.pk],
        )

    def test_active_page_that_sleeps_before_submit_wakes_without_recording_vote(self):
        self.client.force_login(self.user)
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk)
        self.player.update(playing)
        page = self.client.get(reverse("vote:vote"), self.params())
        button = self.page_button(page)
        self.assertNotIn("hx-vals", button)

        self.player.update(Prediction.new())
        with patch.object(Player, "announce"):
            response = self.client.post(
                button["hx-post"],
                HTTP_HX_REQUEST="true",
            )

        trigger = json.loads(response["HX-Trigger"])
        self.assertEqual(response.content, b"")
        self.assertNotIn("HX-Retarget", response)
        self.assertNotIn("HX-Reswap", response)
        self.assertEqual(trigger["player-activated"]["seconds_left"], 0)
        self.assertEqual(
            [layer["sound_id"] for layer in trigger["player-activated"]["layers"]],
            [self.venue_sound.pk],
        )
        self.assertFalse(Vote.objects.exists())
        self.player.refresh_from_db()
        self.assertFalse(self.player.sleeping)

    def test_existing_cooldown_prevents_a_second_vote(self):
        self.client.force_login(self.user)
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk)
        self.player.update(playing)
        first = self.client.post(self.vote_url(), HTTP_HX_REQUEST="true")
        self.assertIn("vote-success", json.loads(first["HX-Trigger"]))
        response = self.client.post(self.vote_url("0"), HTTP_HX_REQUEST="true")
        self.assertEqual(Vote.objects.count(), 1)
        self.assertGreater(json.loads(response["HX-Trigger"])["vote-throttled"]["seconds_left"], 0)
        page = self.client.get(reverse("vote:vote"), self.params())
        self.assertGreater(page.context["throttle_seconds_left"], 0)
        self.assertIn("disabled", self.page_button(page))
        self.assertNotIn("data-vote-prompt-card", page.content.decode())
        self.assertIn("Next vote in", page.content.decode())
        self.assertIn('class="countdown"', page.content.decode())
        self.assertIn("data-vote-cooldown", page.content.decode())

    def test_guest_login_allows_the_original_button_post_to_resume_with_rotated_csrf(self):
        client = Client(enforce_csrf_checks=True)
        page = client.get(reverse("vote:vote"), self.params())
        button_url = self.page_button(page)["hx-post"]
        original_csrf = client.cookies["csrftoken"].value
        gated = client.post(
            button_url,
            {"activation": "1"},
            HTTP_HX_REQUEST="true",
            HTTP_X_CSRFTOKEN=original_csrf,
        )
        self.assertEqual(gated["HX-Trigger"], "auth-required")
        self.assertEqual(gated["HX-Retarget"], "#core_modal_content")
        self.assertContains(gated, "Continue Anonymously")
        self.assertFalse(Vote.objects.exists())
        login = client.post(
            reverse("login:login_anonymously"),
            HTTP_HX_REQUEST="true",
            HTTP_X_CSRFTOKEN=original_csrf,
        )
        self.assertEqual(login.status_code, 200)
        self.assertTrue(json.loads(login["HX-Trigger"])["auth-success"])
        self.assertContains(login, 'id="vote-header"')
        self.assertContains(login, "data-vote-anonymous-icon", count=1)
        self.assertContains(login, 'stroke="currentColor"')
        self.assertNotEqual(client.cookies["csrftoken"].value, original_csrf)
        resumed = client.post(
            button_url,
            {"activation": "1"},
            HTTP_HX_REQUEST="true",
            HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
        )
        self.assertEqual(resumed.status_code, 200)
        active_button = self.assert_active_card(resumed)
        self.assertFalse(Vote.objects.exists())
        self.player.refresh_from_db()
        self.assertFalse(self.player.sleeping)

        voted = client.post(
            active_button["hx-post"],
            {"pleasant": "1"},
            HTTP_HX_REQUEST="true",
            HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value,
        )
        self.assertGreater(json.loads(voted["HX-Trigger"])["vote-success"]["seconds_left"], 0)
        self.assertEqual(Vote.objects.get().section, self.params()["section"])

    def test_listener_vote_starts_prediction_from_the_player_programs_collection(self):
        self.client.force_login(self.user)
        playing = Prediction.new()
        playing.add_layer(self.venue_sound.pk, gain=0.5)
        self.player.update(playing)
        page = self.client.get(reverse("vote:vote"), self.params())
        button_url = self.page_button(page)["hx-post"]
        response = self.client.post(button_url, HTTP_HX_REQUEST="true")
        self.assertIn("vote-success", json.loads(response["HX-Trigger"]))
        with patch.object(Player, "announce") as announce:
            self.assertEqual(_predict_for_player(self.player.pk), 1)
        self.player.refresh_from_db()
        self.assertEqual(
            [layer.sound_id for layer in self.player.playing.layers],
            [self.venue_sound.pk],
        )
        self.assertEqual(list(self.listener.collection.all()), [self.favorite])
        announce.assert_called_once()
