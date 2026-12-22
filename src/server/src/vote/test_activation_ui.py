from html.parser import HTMLParser

from django.test import TestCase
from django.urls import reverse

from core.models import Manager, Player, Prediction, Sound, User
from vote.links import vote_key


class NFCActionParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.actions = []
        self.cards = 0
        self.prompt_cards = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-core-card" in attrs:
            self.cards += 1
        if "data-vote-prompt-card" in attrs:
            self.prompt_cards += 1
        if tag == "button" and "data-nfc-vote" in attrs:
            self.actions.append(attrs)


class SleepingPlayerCardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        owner = User.objects.create_user(
            username="activation-manager", email="activation@example.com"
        )
        manager = Manager.objects.create(user=owner, name="Activation manager")
        cls.player = Player.objects.create(
            manager=manager,
            name="Resting room",
            playing=Prediction.new(),
        )
        cls.sound = Sound.objects.create(
            published=True,
            title="Morning birds",
            file="sounds/morning-birds.wav",
            embeddings=[0.0] * 5,
        )

    def page(self):
        return self.client.get(
            reverse("vote:vote"),
            {"player": self.player.token, "choice": "1", "section": "entry"},
        )

    def test_sleep_card_uses_program_minimum_on_page_and_htmx_swaps(self):
        program = self.player.program
        program.algorithm_min_layers = 4
        program.save(update_fields=["algorithm_min_layers"])

        for route in ("vote", "vote_initial", "vote_tab"):
            with self.subTest(route=route):
                headers = {} if route == "vote" else {"HX-Request": "true"}
                response = self.client.get(
                    reverse(f"vote:{route}"), {"player": vote_key(self.player)}, headers=headers,
                )
                self.assertContains(response, "data-sleep-mark", count=4)
                self.assertContains(response, "bg-[#392b4d]")
                self.assertContains(response, "Sleeping")
                self.assertContains(response, "Mr. Sleepy Head")
                self.assertContains(response, "data-wake-overlay")

    def test_sleeping_player_renders_auth_and_anonymous_activation_actions(self):
        response = self.page()
        html = response.content.decode()
        actions = NFCActionParser(html).actions

        self.assertTrue(response.context["sleeping"])
        self.assertContains(response, 'data-player-sleeping="true"')
        self.assertContains(response, "data-player-activation-card")
        self.assertContains(response, "data-player-activation-layer")
        self.assertContains(response, 'aria-controls="activation-options"')
        self.assertContains(response, '<dialog id="activation-options"')
        self.assertContains(response, '>Wake up</button>', count=1)
        self.assertEqual(len(actions), 2)
        self.assertIn("data-activation-auth", actions[0])
        self.assertIn("data-activation-anonymous", actions[1])
        self.assertContains(response, "OR")
        self.assertContains(response, 'id="vote-card-header"')
        self.assertEqual(actions[0]["aria-label"], "Sign in and wake up this space")
        self.assertEqual(actions[1]["aria-label"], "Wake up this space anonymously")
        self.assertEqual(actions[0]["hx-vals"], '{"activation":"1"}')
        self.assertEqual(
            actions[1]["hx-vals"], '{"activation":"1","anonymous":"1"}'
        )

    def test_authenticated_listener_sees_one_activation_action(self):
        self.client.force_login(self.player.manager.user)
        response = self.page()
        actions = NFCActionParser(response.content.decode()).actions

        self.assertNotContains(response, 'id="activation-options"')
        self.assertContains(response, '>Wake up</button>', count=1)
        self.assertEqual(len(actions), 1)
        self.assertIn("data-activation-authenticated", actions[0])
        self.assertEqual(actions[0]["aria-label"], "Wake up this space")
        self.assertEqual(actions[0]["hx-vals"], '{"activation":"1"}')

    def test_sleeping_artwork_and_vote_strip_only_have_inert_arrows(self):
        for authenticated in (False, True):
            with self.subTest(authenticated=authenticated):
                if authenticated:
                    self.client.force_login(self.player.manager.user)
                response = self.page()
                html = response.content.decode()
                self.assertContains(response, "data-sleep-card", count=1)
                self.assertContains(response, "data-sleep-artwork", count=1)
                self.assertContains(response, 'data-sleep-indicator aria-hidden="true"', count=1)
                self.assertContains(response, "data-sleep-transport", count=1)
                self.assertNotContains(response, "data-submit-vote")
                self.assertNotContains(response, "data-vote-reaction")
                artwork = html.index("data-sleep-artwork")
                strip = html.index("data-sleep-indicator")
                dock = html.index("data-sleep-transport")
                self.assertLess(artwork, strip)
                self.assertIn("This room is resting.", html[strip:dock])
                self.assertEqual(html[artwork:strip].count("<button"), 2)
                self.assertEqual(html[artwork:strip].count('disabled inert aria-hidden="true"'), 2)
                self.assertNotIn("<button", html[strip:dock])
                self.assertEqual(html[strip:dock].count("data-sleep-dot"), 2)
                self.assertIn("data-sleep-line", html[strip:dock])
                self.assertIn(">Wake up</button>", html[dock:])

    def test_sleeping_player_omits_empty_layer_and_playback_chrome(self):
        response = self.page()

        self.assertNotContains(response, "Nothing is playing")
        self.assertNotContains(response, "NO LAYERS")
        self.assertContains(response, 'id="vote-card-header"')
        self.assertNotContains(response, "data-vote-action-layer")
        self.assertNotContains(response, 'aria-label="Show what is playing"')
        self.assertNotContains(response, 'aria-label="Save current sounds"')

    def test_awaken_is_not_rendered_when_sleeping_flag_is_false(self):
        Player.objects.filter(pk=self.player.pk).update(sleeping=False)
        self.player.refresh_from_db()
        response = self.page()

        self.assertFalse(response.context["sleeping"])
        self.assertContains(response, 'data-player-sleeping="false"')
        self.assertNotContains(response, "data-player-activation-card")
        self.assertNotContains(response, "AWAKEN")
        self.assertContains(response, "data-vote-reactions")

    def test_active_player_keeps_the_normal_vote_and_layer_controls(self):
        playing = Prediction.new()
        playing.add_layer(self.sound.pk, gain=0.6)
        self.player.update(playing)
        self.player.refresh_from_db()
        response = self.page()
        html = response.content.decode()
        actions = NFCActionParser(html).actions

        self.assertFalse(response.context["sleeping"])
        self.assertContains(response, 'data-player-sleeping="false"')
        self.assertNotContains(response, "data-player-activation-card")
        self.assertNotContains(response, "AWAKEN")
        self.assertContains(response, "data-vote-reactions")
        self.assertNotContains(response, "data-sleep-card")
        self.assertNotContains(response, "data-vote-prompt-card")
        self.assertContains(response, "data-submit-vote")
        self.assertContains(response, ">SUBMIT VOTE</span>")
        self.assertContains(response, "data-vote-processing")
        self.assertContains(response, "Playing now")
        self.assertContains(response, 'aria-disabled="true"')
        self.assertContains(response, 'hx-trigger="vote:submit"')
        self.assertContains(response, "Please select Like or Dislike before submitting your vote.")
        self.assertEqual(NFCActionParser(html).cards, 1)
        self.assertEqual(NFCActionParser(html).prompt_cards, 0)
        self.assertContains(response, 'aria-label="Choose your vote"')
        self.assertNotContains(response, 'aria-label="Current layer volume"')
        self.assertContains(response, "Morning birds")
        self.assertContains(response, 'id="vote-card-header"')
        self.assertNotContains(response, 'aria-label="Save current sounds"')
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0][":hx-vals"], "submissionPayload")
        self.assertIn("data-submit-vote", actions[0])
