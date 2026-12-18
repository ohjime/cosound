import json
import secrets
from unittest.mock import patch

from django.contrib import admin
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.models import Manager, Player, Prediction, Sound, User
from vote.admin import PlayerAdmin
from vote.links import vote_key, vote_url
from vote.models import Vote


class VoteLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="host", email="host@example.org")
        manager = Manager.objects.create(user=cls.owner, name="Venue manager")
        cls.player = Player.objects.create(manager=manager, name="Venue")
        sound = Sound.objects.create(title="Rain", published=True, embeddings=[0] * 5)
        private = Sound.objects.create(title="Private recording", private_player=cls.player, embeddings=[0] * 5)
        cls.player.program.collection.add(sound)
        mix = Prediction.new()
        mix.add_layer(sound.pk, .5)
        mix.add_layer(private.pk, .3)
        cls.player.update(mix)

    @override_settings(OPERATOR_DASHBOARD_ENABLED=True)
    def test_only_manager_gets_the_share_link_on_playing(self):
        url = reverse("dashboard:player", args=[self.player.pk])
        path = self.player.program.get_absolute_url()
        self.assertNotContains(self.client.get(url), path)
        self.client.force_login(self.owner)
        with patch("dashboard.views.dashboard_version", return_value=1):
            for route in ("player", "playing"):
                page = self.client.get(
                    reverse(f"dashboard:{route}", args=[self.player.pk]),
                    HTTP_HX_REQUEST="true" if route == "playing" else "false",
                )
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
        self.assertNotContains(page, "Private recording")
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
