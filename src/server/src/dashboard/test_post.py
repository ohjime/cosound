from datetime import datetime, timezone
from unittest.mock import call, patch

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import Comment, Manager, Player, PlayerProgram, Post, User
from core.renderer import render_markdown
from explore.models import PublicPost


@override_settings(OPERATOR_DASHBOARD_ENABLED=True, TIME_ZONE="UTC")
class RoomPostTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="operator", email="operator@example.org")
        cls.other = User.objects.create_superuser(username="other", email="other@example.org")
        cls.player = Player.objects.create(manager=Manager.objects.create(user=cls.user, name="A"), name="Hall")
        cls.foreign = Player.objects.create(manager=Manager.objects.create(user=cls.other, name="B"), name="Loft")
        cls.post = cls.player.program.post
        cls.url = reverse("dashboard:post", args=[cls.player.pk])

    def setUp(self):
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=1))
        self.client.force_login(self.user)
        self.original = self.client.get(self.url).json()

    def edit(self, fields, *, action="save", version=None, **extra):
        return self.client.post(self.url, {
            "action": action, "post": fields,
            "version": self.original["version"] if version is None else version, **extra,
        }, content_type="application/json")

    def test_permissions_flag_csrf_and_method(self):
        def denied():
            self.assertEqual(self.client.get(self.url).status_code, 404)
            for action in ("save", "preview"):
                self.assertEqual(self.edit({"article": "Attempt"}, action=action).status_code, 404)

        self.client.logout()
        denied()
        self.client.force_login(self.other)
        denied()
        self.client.force_login(self.user)
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            denied()
        self.assertEqual(self.client.delete(self.url).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        for action in ("save", "preview"):
            response = csrf.post(self.url, {
                "action": action, "post": {"article": "Attempt"}, "version": self.original["version"],
            }, content_type="application/json")
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(self.url).json(), self.original)

    def test_read_has_all_editor_fields_but_no_account_or_player_secrets(self):
        response = self.client.get(self.url)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotContains(response, self.player.token)
        self.assertNotContains(response, self.user.email)
        self.assertEqual(
            set(self.original["post"]),
            {field.name for field in Post._meta.fields if field.editable} - {"id", "composer"},
        )
        self.assertEqual(self.original["post"]["title"], self.player.name)
        self.assertEqual(self.original["timezone"], "UTC")
        self.assertTrue(self.original["can_edit"])
        self.assertEqual(self.original["shared_count"], 1)
        fonts = {item["value"]: item["stack"] for item in self.original["fonts"]}
        self.assertEqual(fonts[""], "var(--font-sans)")
        self.assertEqual(fonts[self.post.font_family], self.post.font_css_stack)

    def test_preview_matches_voting_markdown_without_writing(self):
        article = 'First line\n**Second**\n\n<script>alert(1)</script>\n[unsafe](javascript:alert(1))'
        response = self.edit({"article": article}, action="preview")
        self.assertEqual(response.status_code, 200)
        html = response.json()["html"]
        self.assertEqual(html, render_markdown(article, preserve_line_breaks=True))
        self.assertIn("<br", html)
        self.assertIn("<strong>Second</strong>", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("javascript:", html)
        self.assertEqual(self.client.get(self.url).json(), self.original)

    def test_save_preserves_discussion_and_player_and_roundtrips_all_fields(self):
        comment = Comment.objects.create(post=self.post, user=self.other, body="Listening")
        fields = {
            "title": "Autumn", "article": "    A code block\n\n**Next**", "greeting_style": "Hello",
            "announcers_call": "Live", "announcers_call_font_size": 19, "article_font_size": 23,
            "font_family": "caveat", "article_alignment": "center", "greeting_alignment": "right",
            "title_font": "newsreader", "title_size": 60, "vote_heading_text": "Scheduled",
            "vote_heading_font": "merienda", "vote_heading_style": "normal", "vote_heading_size": 25,
            "vote_hide_playing": True, "vote_hide_room_name": True, "vote_room_label": "Main floor",
            "vote_profile_gap": 0, "vote_room_gap": 11, "vote_card_gap": 13, "vote_tabs_gap": 44,
            "vote_presenter_gap": 96, "publication_date": "2026-11-13T12:35:30",
            "authors": [{"name": "Artist", "role": "Field recording", "url": "https://example.org/"}],
        }
        self.assertEqual(set(fields), set(self.original["post"]))
        previous = self.player.playback_sync
        with patch("dashboard.events._publish") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.edit(fields)
                publish.assert_not_called()
            publish.assert_called_once_with(self.player.pk, "post")
        self.assertEqual(response.status_code, 200, response.content[:300])
        saved = response.json()
        self.assertEqual(saved["post"], fields)
        self.assertNotEqual(saved["version"], self.original["version"])
        self.assertEqual(saved, self.client.get(self.url).json())
        self.assertIn("<strong>Next</strong>", saved["html"])
        self.player.refresh_from_db()
        self.assertEqual(self.player.playback_sync, previous)
        post = self.player.program.post
        self.assertEqual((post.slug, post.composer_id), (self.post.slug, self.user.pk))
        self.assertEqual(post.publication_date, datetime(2026, 11, 13, 12, 35, 30, tzinfo=timezone.utc))
        self.assertEqual(post.comments.get(), comment)
        draft = self.edit({"publication_date": "", "vote_heading_size": None, "authors": []}, version=saved["version"])
        self.assertEqual(draft.json()["post"]["publication_date"], "")
        post.refresh_from_db()
        self.assertIsNone(post.publication_date)
        self.assertIsNone(post.vote_heading_size)
        self.assertEqual(post.authors, [])
        self.assertEqual(post.article, fields["article"])

    def test_rejects_invalid_types_unsafe_inputs_and_unrelated_fields(self):
        for body in ("null", "{}", "{", '["x"]'):
            self.assertEqual(self.client.post(self.url, body, content_type="application/json").status_code, 400)
        self.assertEqual(self.edit({"title": "Test"}, post_id=self.foreign.program.post_id).status_code, 400)
        for name, value in (
            ("composer", self.other.pk), ("id", self.foreign.program.post_id), ("slug", "new"),
            ("title", {}), ("title", ""), ("title_size", 73), ("article_font_size", 11),
            ("font_family", "injected"), ("title_font", "other"), ("vote_heading_font", "<b>"),
            ("article_alignment", "justify"), ("vote_card_gap", -1), ("vote_tabs_gap", 97),
            ("vote_heading_size", 9), ("vote_heading_style", "bold"), ("publication_date", "not-a-date"),
            ("vote_hide_playing", "no"), ("authors", 4), ("authors", [{"name": "No role"}]),
            ("authors", [{"name": "A", "role": "B", "url": "javascript:alert(1)"}]),
            ("authors", [{"name": "A", "role": "B", "url": "https://"}]),
        ):
            with self.subTest(field=name):
                self.assertEqual(self.edit({name: value}).status_code, 400)
        self.assertIn("title", self.edit({"title": ""}).json()["errors"])
        self.assertIn("title_size", self.edit({"title_size": None}).json()["errors"])
        self.assertEqual(self.client.get(self.url).json(), self.original)

    def test_stale_edit_and_relinked_program_cannot_overwrite(self):
        Post.objects.filter(pk=self.post.pk).update(title="Changed elsewhere")
        self.assertEqual(self.edit({"title": "Stale"}).status_code, 409)
        self.assertEqual(self.edit({"article": "Stale"}, action="preview").status_code, 409)
        replacement = Post.objects.create(title="New program post", composer=self.user)
        self.player.program.post = replacement
        self.player.program.save(update_fields=["post"])
        self.assertEqual(self.edit({"title": "Stale"}).status_code, 409)
        self.post.refresh_from_db()
        self.assertEqual(self.post.title, "Changed elsewhere")
        replacement.refresh_from_db()
        self.assertEqual(replacement.title, "New program post")

    def test_linked_programs_require_the_same_operator_and_a_fresh_review(self):
        self.foreign.program.post = self.post
        self.foreign.program.save(update_fields=["post"])
        restricted = self.client.get(self.url)
        self.assertFalse(restricted.json()["can_edit"])
        self.assertNotContains(restricted, self.foreign.name)
        self.assertEqual(self.edit({"title": "Must not change"}).status_code, 403)
        self.foreign.manager = self.player.manager
        self.foreign.save(update_fields=["manager"])
        current = self.client.get(self.url).json()
        self.assertTrue(current["can_edit"])
        self.assertEqual(current["shared_count"], 2)
        self.assertEqual(self.edit({"title": "Stale"}).status_code, 409)
        with patch("dashboard.events._publish") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                saved = self.edit({"title": "A shared post"}, version=current["version"])
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(publish.call_args_list, [call(self.player.pk, "post"), call(self.foreign.pk, "post")])
        self.post.refresh_from_db()
        self.assertEqual(self.post.title, "A shared post")

    def test_unassigned_programs_and_explore_links_are_read_only(self):
        extra = PlayerProgram.objects.create(post=self.post)
        self.assertFalse(self.client.get(self.url).json()["can_edit"])
        self.assertEqual(self.edit({"title": "Change"}).status_code, 403)
        extra.delete()
        PublicPost.objects.create(post=self.post)
        editor = self.client.get(self.url).json()
        self.assertFalse(editor["can_edit"])
        self.assertIn("Explore", editor["reason"])
        self.assertEqual(self.edit({"title": "Change"}, version=editor["version"]).status_code, 403)
        self.post.refresh_from_db()
        self.assertEqual(self.post.title, self.player.name)

    def test_current_manager_is_rechecked_under_lock(self):
        with patch("dashboard.views_post.can_operate", return_value=False):
            self.assertEqual(self.edit({"title": "Change"}).status_code, 404)
        self.assertEqual(self.client.get(self.url).json(), self.original)
