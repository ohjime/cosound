from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from core.models import Comment, Cosound, Listener, PlayerProgram, Manager, Player, Post, Prediction, Sound, User
from vote.models import Vote
from vote.utils import serialize_player_for_carousel


class LocalVotePageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="local-listener", email="local@example.com")
        cls.manager = Manager.objects.create(user=cls.user, name="Room manager")
        cls.sound = Sound.objects.create(
            published=True,
            title="Rain on the roof", file="sounds/do-not-load.wav", embeddings=[0.0] * 5
        )
        cls.other_sound = Sound.objects.create(
            published=True,
            title="Unused collection sound", file="sounds/unused.wav", embeddings=[0.0] * 5
        )
        playing = Prediction.new()
        playing.add_layer(cls.sound.pk, gain=0.65)
        cls.player = Player.objects.create(manager=cls.manager, name="Reading room", playing=playing)
        cls.player.program.collection.add(cls.sound, cls.other_sound)
        cls.player.program.post.title = "Listening together"
        cls.player.program.post.article = "An **article** for this room. <script>alert(1)</script>"
        cls.player.program.post.save()
        cls.params = {"player": cls.player.token, "choice": "1", "section": "west wall"}

    def page(self, *, htmx=False):
        return self.client.get(
            reverse("vote:vote_tab" if htmx else "vote:vote"),
            self.params,
            HTTP_HX_REQUEST="true" if htmx else "false",
        )

    def comment_url(self, name="create_comment", program=None, params=None):
        return reverse(
            f"vote:{name}",
            kwargs={"slug": (program or self.player.program).post.slug},
        ) + "?" + urlencode(params or self.params)

    def test_nfc_page_shows_post_and_venue_tabs_without_audio(self):
        response = self.page()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'aria-label="Venue sections"')
        self.assertNotContains(response, 'id="user-details"')
        self.assertContains(response, "Listening together")
        self.assertContains(response, "An <strong>article</strong> for this room.")
        self.assertContains(response, "Discussion")
        self.assertContains(response, "Rain on the roof")
        self.assertNotContains(response, "Unused collection sound")
        self.assertNotContains(response, "sounds/do-not-load.wav")
        self.assertNotContains(response, '"sound_file"')
        self.assertNotContains(response, "data-cosound-mixer-root")
        self.assertNotContains(response, "mountStore(")
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertNotContains(response, "VOTE SENT")
        self.assertContains(response, "<span>Mix</span> <span>Description</span>")
        self.assertContains(response, "Recent Voters")
        self.assertContains(response, "data-vote-skeleton-row", count=3)
        self.assertContains(response, 'id="vote-comments"')
        self.assertContains(response, "data-vote-comment-count")
        self.assertRegex(response.content.decode(), r'Discussion</span>\s+<span[^>]+data-vote-comment-count')
        self.assertNotContains(response, "Add to favourite sounds")
        self.assertContains(response, "Not logged in")
        self.assertNotContains(response, "Join cosound")
        self.assertContains(response, "data-vote-sign-in")
        self.assertContains(response, "<span>About This</span> <span>Place</span>")
        top, panels = response.content.decode().split('<section id="vote-description"', 1)
        self.assertIn('data-vote-room-name', top)
        self.assertNotIn(">Reading room</h2>", top)
        self.assertRegex(top, r">\s*Listening together</h1>")
        description, after_description = panels.split('<section id="vote-comments"', 1)
        comments, about = after_description.split('<section id="vote-about"', 1)
        self.assertNotIn("Discussion", description)
        self.assertLess(comments.index("Recent Voters"), comments.index("Discussion"))
        self.assertNotRegex(description, r">\s*Listening together</h[12]>")
        self.assertIn(">Reading room</h2>", about)
        self.assertNotContains(response, "Presenting")
        self.assertFalse(Vote.objects.exists())
        self.assertEqual(response.context["player"].pk, self.player.pk)
        self.assertEqual(response.context["section"], "west wall")

    def test_recent_voters_show_only_the_latest_three_unique_room_voters_without_private_profiles(self):
        url = reverse("vote:recent_voters")
        self.assertContains(self.client.get(url, self.params), "No votes at this place yet.")
        self.assertEqual(self.client.get(url, {"player": "unknown"}).status_code, 404)
        self.assertEqual(self.client.post(url, self.params).status_code, 405)
        named = Listener.objects.create(user=self.user)
        guest = Listener.objects.create(user=User.objects.create_user(
            username="private-guest", email="private-guest@anon.cosound.ca",
        ))
        elsewhere = Listener.objects.create(user=User.objects.create_user(
            username="different-room", email="different@example.com",
        ))
        older = Listener.objects.create(user=User.objects.create_user(
            username="older-listener", email="older@example.com",
        ))
        dropped = Listener.objects.create(user=User.objects.create_user(
            username="dropped-listener", email="dropped@example.com",
        ))
        other_player = Player.objects.create(manager=self.manager, name="Other room")
        mix = Cosound.get_or_create_from_layers([(self.sound.pk, 0.65)])
        for listener, room, pleasant in (
            (dropped, self.player, 1), (older, self.player, 1),
            (named, self.player, 1), (named, self.player, 1),
            (guest, self.player, 1), (named, self.player, 0),
            (elsewhere, other_player, 0),
        ):
            Vote.objects.create(voter=listener, player=room, cosound=mix, pleasant=pleasant)
        public = self.client.get(url, self.params)
        self.assertContains(public, "<li ", count=3)
        self.assertContains(public, ">Listener<", count=2)
        self.assertContains(public, "Upvoted", count=2)
        self.assertContains(public, "Downvoted", count=1)
        self.assertNotContains(public, "<img")
        self.assertNotContains(public, self.user.username)
        self.assertNotContains(public, guest.user.username)
        self.assertIn("no-store", public.headers["Cache-Control"])
        self.client.force_login(guest.user)
        guest_view = self.client.get(url, self.params)
        self.assertNotContains(guest_view, self.user.username)
        self.assertContains(guest_view, guest.user.username)
        self.assertContains(guest_view, escape(guest.user.avatar_url))
        self.client.force_login(self.user)
        signed_in = self.client.get(url, self.params)
        self.assertContains(signed_in, self.user.username, count=1)
        self.assertContains(signed_in, escape(self.user.avatar_url), count=1)
        self.assertContains(signed_in, guest.user.username, count=1)
        self.assertContains(signed_in, escape(guest.user.avatar_url), count=1)
        self.assertContains(signed_in, 'data-vote-anonymous-icon', count=1)
        self.assertContains(signed_in, 'badge-secondary', count=2)
        self.assertNotContains(signed_in, guest.user.email)
        self.assertNotContains(signed_in, elsewhere.user.username)
        html = signed_in.content.decode()
        self.assertLess(html.index(self.user.username), html.index(guest.user.username))
        self.assertLess(html.index("Downvoted"), html.index(self.user.username))
        self.assertContains(signed_in, older.user.username, count=1)
        self.assertNotContains(signed_in, dropped.user.username)
        self.assertEqual(Vote.objects.count(), 7)
        self.player.program.post.publication_date = None
        self.player.program.post.save(update_fields=["publication_date"])
        self.assertEqual(self.client.get(url, self.params).status_code, 404)

    def test_upvote_post_preserves_verse_lines_and_stanzas(self):
        post = self.player.program.post
        post.article = "First line\r\n**Second line**\r\n\r\nThird line\r\nFourth line"
        post.save(update_fields=["article"])

        for htmx in (False, True):
            with self.subTest(htmx=htmx):
                self.assertContains(
                    self.page(htmx=htmx),
                    "<p>First line<br>\n<strong>Second line</strong></p>\n"
                    "<p>Third line<br>\nFourth line</p>",
                )

    def test_about_tab_shows_bio_media_without_mixing_it_into_the_post(self):
        self.player.bio = (
            "About this room\n\n"
            "![Room photo](<https://example.com/room.png>)\n\n"
            '[[youtube id="dQw4w9WgXcQ" caption="Listen here"]]\n\n'
            '[[video url="https://example.com/room.webm" caption="A tour"]]\n\n'
            '![Unsafe](javascript:alert(1))\n\n'
            '<iframe src="https://example.com/elsewhere"></iframe>\n\n'
            '[[video url="javascript:evil()"]]\n\n'
            '<img src="http://example.com/insecure.png" onerror="alert(1)">'
        )
        self.player.save(update_fields=["bio"])
        response = self.page()
        html = response.content.decode()
        self.assertContains(response, 'aria-controls="vote-description"')
        self.assertContains(response, 'aria-controls="vote-about"')
        description, about = html.split('<section id="vote-about"', 1)
        self.assertIn("Discussion", description)
        self.assertNotIn("Discussion", about)
        self.assertIn("About this room", about)
        self.assertIn('src="https://example.com/room.png"', about)
        self.assertIn('loading="lazy"', about)
        self.assertIn("youtube-nocookie.com/embed/dQw4w9WgXcQ", about)
        self.assertIn('src="https://example.com/room.webm"', about)
        self.assertNotIn('src="javascript:', about)
        self.assertNotIn('src="http://example.com/insecure.png"', about)
        self.assertNotIn('src="https://example.com/elsewhere"', about)
        self.assertNotIn("onerror=", about)

    def test_vote_post_uses_independent_typography_options(self):
        post = self.player.program.post
        post.article_alignment = "center"
        post.greeting_alignment = "right"
        post.article_font_size = 28
        post.announcers_call_font_size = 23
        post.announcers_call = "Listen closely"
        post.save()
        response = self.page()
        self.assertContains(response, 'style="text-align: right"')
        self.assertContains(response, "text-align: center; font-size: 28px")
        self.assertContains(response, "font-size: 23px")
        self.assertRegex(response.content.decode(), r'data-vote-playing-label[^>]+font-size: 23px[^>]*>Playing now<')

    def test_vote_letterhead_displays_publication_date_and_custom_title(self):
        post = self.player.program.post
        post.title_font = "newsreader"
        post.title_size = 56
        post.greeting_alignment = "right"
        post.save()
        response = self.page()
        self.assertContains(response, "data-post-date")
        self.assertRegex(response.content.decode(), r"data-post-letterhead[^>]+flex-row-reverse")
        self.assertContains(response, "--post-title-size: 56px; font-family: &quot;Newsreader&quot;, serif")
        post.greeting_alignment = "left"
        post.save(update_fields=["greeting_alignment"])
        self.assertNotContains(self.page(), "flex-row-reverse")

    def test_heading_visibility_and_spacing_are_configurable_without_hiding_about(self):
        post = self.player.program.post
        post.vote_hide_playing = post.vote_hide_room_name = True
        post.vote_card_gap = 0
        post.vote_tabs_gap = 48
        post.save()
        response = self.page()
        self.assertNotContains(response, "data-vote-playing-label")
        self.assertNotContains(response, "data-vote-room-name")
        self.assertContains(response, "data-vote-post-title")
        self.assertContains(response, "margin-top: 0px; margin-bottom: 48px")
        self.assertIn(">Reading room</h2>", response.content.decode().split('<section id="vote-about"', 1)[1])

    def test_custom_player_subtitle_does_not_rename_post_or_place(self):
        self.assertRegex(self.page().content.decode(), r'data-vote-room-name[^>]+>Reading room</p>')
        post = self.player.program.post
        post.vote_room_label = "Listen & relax"
        post.save(update_fields=["vote_room_label"])
        html = self.page().content.decode()
        self.assertRegex(html, r'data-vote-room-name[^>]+>Listen &amp; relax</p>')
        self.assertRegex(html, r'data-vote-post-title[^>]+>Listening together</h1>')
        self.assertIn(">Reading room</h2>", html.split('<section id="vote-about"', 1)[1])

    def test_unpublished_post_keeps_about_without_exposing_draft_discussion(self):
        self.player.program.post.publication_date = None
        self.player.program.post.save(update_fields=["publication_date"])
        self.player.bio = "A public room description."
        self.player.save(update_fields=["bio"])
        response = self.page()
        self.assertContains(response, "A public room description.")
        self.assertNotContains(response, 'id="vote-description"')
        self.assertNotContains(response, 'id="vote-comments"')
        self.assertNotContains(response, "Listening together")

    def test_metadata_does_not_resolve_sound_files_or_change_gains(self):
        with patch.object(Sound, "asLayer", side_effect=AssertionError("Audio serializer called")):
            layers = serialize_player_for_carousel(self.player)
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0]["sound_gain"], 0.65)
        self.assertNotIn("sound_file", layers[0])

    def test_tab_reads_latest_prediction_and_listener_likes(self):
        listener = Listener.objects.create(user=self.user)
        listener.collection.add(self.other_sound)
        self.client.force_login(self.user)
        playing = Prediction.new()
        playing.add_layer(self.other_sound.pk, gain=0.2)
        self.player.update(playing)
        response = self.page(htmx=True)
        self.assertContains(response, "Unused collection sound")
        self.assertNotContains(response, "Rain on the roof")
        self.assertEqual(response.context["layers"][0]["sound_gain"], 0.2)
        self.assertTrue(response.context["layers"][0]["saved"])

    def test_empty_prediction_and_invalid_player_have_clear_empty_states(self):
        self.player.update(Prediction.new())
        response = self.page(htmx=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["layers"], [])
        response = self.client.get(reverse("vote:vote"), {"player": "missing"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["player"])

    def test_about_reuses_the_home_article(self):
        response = self.client.get(reverse("vote:about"), self.params, HTTP_HX_REQUEST="true")
        self.assertContains(response, "Sound, chosen by the room")
        self.assertNotContains(response, "vote-display-layers")

    def test_draft_writing_and_comments_are_hidden_but_prediction_still_renders(self):
        self.player.program.post.publication_date = None
        self.player.program.post.save(update_fields=["publication_date"])
        response = self.page(htmx=True)
        self.assertContains(response, "Rain on the roof")
        self.assertNotContains(response, "Listening together")
        self.assertNotContains(response, "An <strong>article</strong>")
        self.assertEqual(self.client.get(self.comment_url("discussion")).status_code, 404)
        self.client.force_login(self.user)
        self.assertEqual(self.client.post(self.comment_url(), {"body": "Hidden"}).status_code, 404)

    def test_comments_belong_to_base_post_and_are_permanent_per_listener(self):
        self.client.force_login(self.user)
        response = self.client.post(self.comment_url(), {"body": "My first response"}, HTTP_HX_REQUEST="true")
        self.assertContains(response, "My first response")
        comment = Comment.objects.get()
        self.assertEqual(type(comment.post), Post)
        self.assertEqual(comment.post_id, self.player.program.post_id)
        response = self.client.post(self.comment_url(), {"body": "A replacement"}, HTTP_HX_REQUEST="true")
        self.assertContains(response, "already commented")
        self.assertContains(response, 'hx-swap-oob="outerHTML">1</span>')
        self.assertEqual(Comment.objects.count(), 1)
        self.assertEqual(Comment.objects.get().body, "My first response")

    def test_comment_auth_validation_and_http_methods(self):
        self.assertEqual(self.client.post(self.comment_url(), {"body": "Hello"}).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.comment_url()).status_code, 405)
        for body in ("   ", "x" * 2001):
            response = self.client.post(self.comment_url(), {"body": body}, HTTP_HX_REQUEST="true")
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Comment.objects.exists())
        response = self.client.post(self.comment_url(), {"body": "Without HTMX"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(parse_qs(urlsplit(response.url).query)["player"], [self.player.token])
        self.assertEqual(urlsplit(response.url).fragment, f"local-discussion-{self.player.program_id}")

    def test_post_switch_rejects_old_forms_and_keeps_old_discussion(self):
        old_post = self.player.program
        Comment.objects.create(post=old_post.post, user=self.user, body="Old discussion")
        replacement = PlayerProgram.objects.create(post=Post.objects.create(title="New program", composer=self.user, publication_date=timezone.now()))
        self.player.program = replacement
        self.player.save(update_fields=["program"])
        self.client.force_login(self.user)
        response = self.client.post(
            self.comment_url(program=old_post), {"body": "Stale form"}
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            self.comment_url(program=replacement),
            {"body": "New discussion"},
            HTTP_HX_REQUEST="true",
        )
        self.assertContains(response, "New discussion")
        self.assertNotContains(response, "Old discussion")
        self.assertTrue(old_post.post.comments.filter(body="Old discussion").exists())

    def test_comments_escape_text_and_paginate_with_nfc_context(self):
        for index in range(11):
            user = User.objects.create_user(username=f"room-{index}", email=f"room-{index}@example.com")
            Comment.objects.create(post=self.player.program.post, user=user, body=f"<script>comment {index}</script>")
        response = self.client.get(self.comment_url("discussion"))
        self.assertNotContains(response, "<script>comment")
        self.assertContains(response, "&lt;script&gt;")
        page_url = next(item["url"] for item in response.context["pagination_items"] if item.get("number") == 2)
        self.assertEqual(parse_qs(urlsplit(page_url).query), {**{key: [value] for key, value in self.params.items()}, "page": ["2"]})
        self.assertContains(self.client.get(page_url), "comment 0")

    def test_login_partial_updates_the_header_identity(self):
        request = RequestFactory().get(reverse("vote:vote"))
        request.user = self.user
        html = render_to_string("vote/index.html#post_login", request=request)
        self.assertIn('id="vote-header"', html)
        self.assertIn('hx-swap-oob="outerHTML"', html)
        self.assertNotIn("Edit profile for", html)
        self.assertNotIn("/avatars/", html)
        self.assertIn(f'href="{reverse("app:home_page")}?tab=about"', html)
        self.assertIn('aria-controls="vote-help"', html)
        self.assertNotIn('<dialog id="vote-help"', html)
        self.assertIn('aria-label="Home"', html)
        self.assertIn('data-vote-home-icon', html)
        self.assertEqual(html.count('stroke-width="1.8"'), 2)
        self.assertEqual(html.count("<svg "), 2)
        self.assertNotIn('<span>HOME</span>', html)
        self.assertIn('aria-label="Help"', html)
        self.assertIn('data-vote-help-icon', html)
        self.assertNotIn('<span>HELP</span>', html)
        self.assertRegex(html, r"data-vote-greeting[^>]+>Voting as</p>")
        self.assertRegex(html, rf'data-vote-user-badge[^>]*>\s*<span>{self.user.username}</span>\s*</button>')
        self.assertNotIn('data-vote-anonymous-icon', html)

    def test_voting_help_is_a_dialog_on_vote_only(self):
        vote = self.client.get(reverse("vote:vote"), self.params)
        self.assertContains(vote, '<dialog id="vote-help"', count=1)
        self.assertContains(vote, "Voting help")
        self.assertContains(vote, 'aria-controls="vote-help"')
        home = self.client.get(reverse("app:home_page"))
        self.assertNotContains(home, 'id="vote-help"')
        self.assertEqual(self.client.get("/help/").status_code, 404)

    def test_unauthenticated_save_and_vote_open_shared_guest_login(self):
        for url in (reverse("library:save"), reverse("vote:submit_vote") + "?" + urlencode(self.params)):
            response = self.client.post(
                url,
                HTTP_HX_REQUEST="true",
                HTTP_HX_CURRENT_URL="http://testserver/vote/?" + urlencode(self.params),
            )
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Continue Anonymously")
            self.assertEqual(response.headers["HX-Retarget"], "#core_modal_content")
            self.assertFalse(Vote.objects.exists())
