from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.templatetags.static import static
from django.test import TestCase
from django.urls import resolve, reverse

from core.discussion import build_discussion_context
from core.models import Comment, PlayerProgram, Manager, Player, Sound, Post, Prediction


class PlayerProgramAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(
            username="post-admin", email="post-admin@example.com", password="pw"
        )
        cls.manager = Manager.objects.create(user=cls.admin, name="Post manager")
        cls.player = Player.objects.create(manager=cls.manager, name="Garden player")
        cls.sound = Sound.objects.create(
            published=True,
            file="sounds/garden.wav", title="Garden birds", embeddings=[0, 0, 0, 0, 0]
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def post_fields(self, **overrides):
        return {
            "announcers_call": "Now sharing",
            "title": "Garden writing",
            "greeting_style": "Dear Listener",
            "font_family": "newsreader",
            "article": "Listen to the **garden**.",
            "authors_present": "1",
            "authors_name": ["Garden author"],
            "authors_role": ["Writer"],
            "authors_url": ["https://example.com/garden"],
            "composer": str(self.admin.pk),
            **overrides,
        }

    def player_fields(self, **overrides):
        return {
            "name": self.player.name,
            "bio": self.player.bio,
            "manager": self.manager.pk,
            "location": self.player.location,
            "sleeping": "on",
            "state_refresh_interval_seconds": 30,
            "mix_transition_seconds": self.player.mix_transition_seconds,
            **overrides,
        }

    def program_fields(self, **overrides):
        return {
            "post": self.player.program.post_id,
            "collection": [],
            "algorithm_refresh_interval_seconds": 30,
            "algorithm_active_listener_minutes": 5,
            "algorithm_sleep_after_minutes": 180,
            "algorithm_min_layers": 2,
            "algorithm_max_layers": 5,
            "algorithm_minimum_hold_seconds": 120,
            "algorithm_maximum_stay_seconds": 180,
            "algorithm_disagreement_penalty": 0.25,
            "algorithm_exploration_probability": 0.5,
            "algorithm_exploration_size": 5,
            "chime_volume": 0.5,
            "reverb_send_percent": 100,
            "track_reverb_overrides-TOTAL_FORMS": 0,
            "track_reverb_overrides-INITIAL_FORMS": 0,
            "baseline": "",
            **overrides,
        }

    def test_add_page_exposes_shared_writing_and_local_collection(self):
        response = self.client.get(reverse("admin:core_post_add"))

        self.assertContains(response, static("core/vendor/easymde.min.js"))
        self.assertContains(response, "data-authors-widget")
        self.assertContains(response, 'id="id_font_family"')
        self.assertNotContains(response, 'id="id_cosound"')
        self.assertNotContains(response, 'id="id_publication_date"')
        response = self.client.get(reverse("admin:core_playerprogram_add"))
        self.assertContains(response, 'id="id_post"')
        self.assertContains(response, 'id="id_collection"')

    def test_live_description_preview_renders_unsaved_text_and_typography(self):
        url = reverse("admin:core_post_preview")
        self.assertContains(self.client.get(reverse("admin:core_post_add")), f'data-post-preview-url="{url}"')
        count = Post.objects.count()
        payload = self.post_fields(
            article="First line\n**Second line** <script>alert(1)</script>",
            article_alignment="center", greeting_alignment="right", article_font_size=26,
        )
        response = self.client.post(url, payload)
        self.assertContains(response, "First line<br>")
        self.assertContains(response, "<strong>Second line</strong>")
        self.assertContains(response, "&quot;Newsreader&quot;, serif")
        self.assertContains(response, "text-align: center; font-size: 26px")
        self.assertContains(response, "text-align: right")
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertEqual(Post.objects.count(), count)
        self.assertEqual(self.client.post(url, {**payload, "article_font_size": "200"}).status_code, 400)

    def test_letterhead_preview_flips_and_rejects_center(self):
        url = reverse("admin:core_post_preview")
        payload = self.post_fields(
            title="October listening", title_font="newsreader", title_size=54,
            greeting_alignment="right", article_alignment="left", article_font_size=20,
            publication_date="2026-10-24T12:00:00+00:00",
        )
        response = self.client.post(url, payload)
        self.assertContains(response, "Oct 24, 2026")
        self.assertContains(response, 'datetime="2026-10-24"')
        self.assertContains(response, "flex-row-reverse")
        self.assertContains(response, "--post-title-size: 54px; font-family: &quot;Newsreader&quot;, serif")
        self.assertEqual(self.client.post(url, {**payload, "greeting_alignment": "center"}).status_code, 400)
        self.assertEqual(self.client.post(url, {**payload, "title_size": "90"}).status_code, 400)

    def test_preview_requires_post_editing_permission(self):
        viewer = get_user_model().objects.create_user(
            username="post-viewer", email="viewer@example.com", is_staff=True,
        )
        self.client.force_login(viewer)
        response = self.client.post(reverse("admin:core_post_preview"), self.post_fields())
        self.assertEqual(response.status_code, 403)

    def test_add_saves_shared_writing_and_collection_and_publishes_without_cosound(self):
        response = self.client.post(
            reverse("admin:core_post_add"),
            self.post_fields(_publish="1"),
        )

        self.assertEqual(response.status_code, 302)
        shared = Post.objects.get(title="Garden writing")
        response = self.client.post(
            reverse("admin:core_playerprogram_add"),
            self.program_fields(post=shared.pk, collection=[self.sound.pk]),
        )
        self.assertEqual(response.status_code, 302)
        post = PlayerProgram.objects.get(post=shared)
        self.assertEqual(post.post.article, "Listen to the **garden**.")
        self.assertEqual(post.post.font_family, "newsreader")
        self.assertEqual(post.post.authors, [
            {"name": "Garden author", "role": "Writer", "url": "https://example.com/garden"}
        ])
        self.assertEqual(list(post.collection.all()), [self.sound])
        self.assertIsNotNone(post.post.publication_date)

    def test_post_editor_saves_optional_typography(self):
        response = self.client.post(
            reverse("admin:core_post_add"),
            self.post_fields(
                article_alignment="center", greeting_alignment="right",
                article_font_size=32, announcers_call_font_size=22, title_font="newsreader", title_size=54,
                vote_heading_text="On the speakers now", vote_heading_font="newsreader",
                vote_heading_size=27, vote_heading_style="normal",
                vote_hide_playing="on", vote_hide_room_name="on", vote_room_label="Quiet reading area",
                vote_profile_gap=0, vote_card_gap=16, vote_tabs_gap=52,
            ),
        )
        self.assertEqual(response.status_code, 302)
        post = Post.objects.get(title="Garden writing")
        self.assertEqual(post.article_alignment, "center")
        self.assertEqual(post.greeting_alignment, "right")
        self.assertEqual(post.article_font_size, 32)
        self.assertEqual((post.title_font, post.title_size), ("newsreader", 54))
        self.assertEqual(post.announcers_call_font_size, 22)
        self.assertEqual(post.vote_heading_text, "On the speakers now")
        self.assertEqual(post.vote_heading_size, 27)
        self.assertEqual(post.vote_heading_style, "normal")
        self.assertIn("Newsreader", post.vote_heading_font_css_stack)
        self.assertTrue(post.vote_hide_playing)
        self.assertTrue(post.vote_hide_room_name)
        self.assertEqual(post.vote_room_label, "Quiet reading area")
        self.assertEqual((post.vote_profile_gap, post.vote_card_gap, post.vote_tabs_gap), (0, 16, 52))

    def test_player_editor_saves_long_markdown_bio_with_media(self):
        url = reverse("admin:core_player_change", args=[self.player.pk])
        self.assertContains(self.client.get(url), 'data-player-bio="true"')
        bio = ("A room for listening. " * 20) + '\n\n[[youtube id="dQw4w9WgXcQ"]]'
        response = self.client.post(url, self.player_fields(bio=bio))
        self.assertEqual(response.status_code, 302)
        self.player.refresh_from_db()
        self.assertEqual(self.player.bio, bio)

    def test_program_editor_can_set_track_reverb_without_sound_admin_permission(self):
        editor = get_user_model().objects.create_user(
            username="program-editor", email="editor@example.com", is_staff=True,
        )
        editor.user_permissions.add(Permission.objects.get(codename="change_playerprogram"))
        self.client.force_login(editor)
        url = reverse("admin:core_playerprogram_change", args=[self.player.program_id])
        page = self.client.get(url)
        picker = page.context["inline_admin_formsets"][0].formset.empty_form["sound"]
        self.assertIn(self.sound.title, str(picker))
        self.assertNotIn("data-ajax--url", str(picker))

        data = self.program_fields(collection=[self.sound.pk], reverb_send_percent=25)
        data.update({
            "track_reverb_overrides-TOTAL_FORMS": 1,
            "track_reverb_overrides-0-sound": self.sound.pk,
            "track_reverb_overrides-0-send_percent": 0,
        })
        self.assertRedirects(self.client.post(url, data), reverse("admin:core_playerprogram_changelist"))
        self.player.program.refresh_from_db()
        self.assertEqual(self.player.program.reverb_send_percent, 25)
        self.assertEqual(self.player.program.track_reverb_overrides.get(sound=self.sound).send_percent, 0)

    def test_existing_program_can_publish_with_an_empty_collection(self):
        post = PlayerProgram.objects.create(post=Post.objects.create(title="Draft", composer=self.admin))

        response = self.client.post(
            reverse("admin:core_post_change", args=[post.post_id]),
            self.post_fields(_publish="1"),
        )

        self.assertEqual(response.status_code, 302)
        post.refresh_from_db()
        self.assertIsNotNone(post.post.publication_date)
        self.assertFalse(post.collection.exists())

    def test_player_editor_links_to_its_post_and_uses_a_post_picker(self):
        response = self.client.get(
            reverse("admin:core_player_change", args=[self.player.pk])
        )

        self.assertContains(response, 'id="id_mix_transition_seconds"')
        self.assertContains(response, 'id="id_program"')
        self.assertContains(
            response,
            reverse("admin:core_playerprogram_change", args=[self.player.program_id]),
        )
        self.assertContains(response, "writing and sound collection")
        self.assertNotContains(response, 'id="id_sounds"')

    def test_player_editor_sets_fade_for_next_mix_and_validates_range(self):
        url = reverse("admin:core_player_change", args=[self.player.pk])
        data = self.player_fields(program=self.player.program_id, mix_transition_seconds="12.5")
        timeline = self.player.playback_sync
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.player.refresh_from_db()
        self.assertEqual(self.player.mix_transition_seconds, 12.5)
        self.assertEqual(self.player.playback_sync, timeline)
        for invalid in ("-1", "61"):
            response = self.client.post(url, {**data, "mix_transition_seconds": invalid})
            self.assertIn("mix_transition_seconds", response.context["adminform"].form.errors)
        self.player.refresh_from_db()
        self.assertEqual(self.player.mix_transition_seconds, 12.5)

    def test_player_add_can_omit_the_post_and_receive_an_editable_program(self):
        response = self.client.post(
            reverse("admin:core_player_add"),
            self.player_fields(
                name="New player",
                bio="New writing",
                program="",
            ),
        )

        self.assertEqual(response.status_code, 302)
        player = Player.objects.get(name="New player")
        self.assertEqual(player.program.post.title, "New player")
        self.assertEqual(player.program.post.article, "New writing")
        self.assertEqual(player.program.post.composer, self.admin)

    def test_player_editor_can_assign_a_different_program(self):
        replacement = PlayerProgram.objects.create(post=Post.objects.create(title="Replacement", composer=self.admin))
        original_id = self.player.program_id

        response = self.client.post(
            reverse("admin:core_player_change", args=[self.player.pk]),
            self.player_fields(program=replacement.pk),
        )

        self.assertEqual(response.status_code, 302)
        self.player.refresh_from_db()
        self.assertEqual(self.player.program, replacement)
        self.assertTrue(PlayerProgram.objects.filter(pk=original_id).exists())

    def test_switching_an_awake_player_wakes_the_new_program(self):
        self.player.program.collection.add(self.sound)
        old_mix = Prediction.new()
        old_mix.add_layer(self.sound.pk)
        self.player.update(old_mix)
        next_sound = Sound.objects.create(
            published=True,
            file="sounds/new-room.wav", title="New room", embeddings=[0] * 5
        )
        replacement = PlayerProgram.objects.create(
            post=Post.objects.create(title="New room", composer=self.admin),
            baseline=next_sound,
        )
        replacement.collection.add(next_sound)

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("admin:core_player_change", args=[self.player.pk]),
                self.player_fields(program=replacement.pk, sleeping=""),
            )

        self.assertEqual(response.status_code, 302)
        self.player.refresh_from_db()
        self.assertEqual(self.player.program, replacement)
        self.assertFalse(self.player.sleeping)
        self.assertEqual(
            [layer.sound_id for layer in self.player.playing.layers],
            [next_sound.pk],
        )

    def test_upload_forms_render_and_post_to_this_host_on_the_admin_subdomain(self):
        # django-file-form reverses its upload route while building the form,
        # against the per-request urlconf. When admin.cosound.ca served a
        # urlconf without those routes, every page with a file field raised
        # NoReverseMatch, and the upload had nowhere to post even if it had not.
        # Sounds go straight to S3; the chime posts back here instead.
        with self.settings(ROOT_URLCONF="config.urls_admin"):
            pages = {
                reverse("admin:core_playerprogram_change", args=[self.player.program_id]): "tus_upload",
                reverse("admin:core_playerprogram_add"): "tus_upload",
                reverse("admin:core_sound_change", args=[self.sound.pk]): "s3_upload",
                reverse("admin:core_sound_add"): "s3_upload",
            }
            for page, route in pages.items():
                with self.subTest(page=page):
                    response = self.client.get(page)
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, f'value="{reverse(route)}"')

            self.assertEqual(resolve(reverse("s3_upload")).func.__name__, "create_upload")
            self.assertEqual(resolve(reverse("tus_upload")).func.__name__, "start_upload")
            self.assertEqual(
                resolve(reverse("tus_upload_chunks", args=["resource"])).func.__name__,
                "handle_upload",
            )


class UserAdminAddTests(TestCase):
    def test_add_form_includes_required_email_and_creates_user(self):
        admin = get_user_model().objects.create_superuser(
            username="user-admin", email="user-admin@example.com", password="pw"
        )
        self.client.force_login(admin)
        url = reverse("admin:core_user_add")
        page = self.client.get(url)
        self.assertContains(page, 'id="id_email"')
        data = {
            "username": "new-listener",
            "email": "new-listener@example.com",
            "usable_password": "true",
            "password1": "a secure test password 123",
            "password2": "a secure test password 123",
        }
        for formset in page.context["inline_admin_formsets"]:
            prefix = formset.formset.prefix
            data.update({
                f"{prefix}-TOTAL_FORMS": "0",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-MIN_NUM_FORMS": "0",
                f"{prefix}-MAX_NUM_FORMS": "1000",
            })
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            get_user_model().objects.filter(email="new-listener@example.com").exists()
        )


class SharedDiscussionContextTests(TestCase):
    def test_pagination_preserves_player_route_and_replaces_existing_page(self):
        composer = get_user_model().objects.create_user(
            username="discussion-composer", email="discussion-composer@example.com"
        )
        program = PlayerProgram.objects.create(post=Post.objects.create(title="A local discussion", composer=composer))
        for index in range(11):
            listener = get_user_model().objects.create_user(
                username=f"discussion-listener-{index}",
                email=f"discussion-listener-{index}@example.com",
            )
            Comment.objects.create(post=program.post, user=listener, body=f"Response {index}")
        discussion_url = "/vote/comments/?player=token&choice=up&section=water&page=1#discussion"

        context = build_discussion_context(
            program.post, composer,
            discussion_url=discussion_url,
            comment_url="/vote/comments/new/?player=token&section=water",
            dom_id="player-discussion",
        )

        second_page = next(item for item in context["pagination_items"] if item.get("number") == 2)
        url = urlsplit(second_page["url"])
        self.assertEqual(url.path, "/vote/comments/")
        self.assertEqual(url.fragment, "discussion")
        self.assertEqual(parse_qs(url.query), {
            "player": ["token"], "choice": ["up"], "section": ["water"], "page": ["2"]
        })
        self.assertEqual(context["post"], program.post)
        self.assertEqual(context["comment_count"], 11)
        self.assertEqual(context["dom_id"], "player-discussion")
