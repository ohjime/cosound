from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.models import Comment, Post, User


class AdminNavigationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = User.objects.create_user(
            username="moderator", email="moderator@example.com", is_staff=True
        )
        cls.author = User.objects.create_user(
            username="local-listener", email="listener@example.com"
        )
        post = Post.objects.create(title="Evening soundscape", composer=cls.staff)
        cls.comment = Comment.objects.create(
            post=post, user=cls.author,
            body="<b>Nice work</b>\n" + ("Long comment. " * 12) + "NOT IN THE PREVIEW",
        )

    def sidebar(self):
        request = RequestFactory().get(reverse("admin:index"))
        request.user = User.objects.get(pk=self.staff.pk)
        return {
            str(item["link"]): (str(item["title"]), item["has_permission"])
            for group in admin.site.get_sidebar_list(request)
            for item in group["items"]
        }

    def test_main_sidebar_order_and_extended_navigation(self):
        request = RequestFactory().get(reverse("admin:index"))
        request.user = User(is_staff=True, is_superuser=True, is_active=True)
        sidebar = admin.site.get_sidebar_list(request)
        self.assertEqual(
            [str(item["title"]) for group in sidebar for item in group["items"]],
            ["Sounds", "Player-only sounds", "Players", "Programs", "Votes", "Posts", "Comments"],
        )
        app_list = admin.site.get_app_list(request)
        app_models = {model["object_name"] for app in app_list for model in app["models"]}
        self.assertTrue({"Manager", "Listener"}.issubset(app_models))

    def test_sidebar_labels_respect_existing_permissions(self):
        programs = reverse("admin:core_playerprogram_changelist")
        votes = reverse("admin:vote_vote_changelist")
        comments = reverse("admin:core_comment_changelist")
        navigation = self.sidebar()
        self.assertEqual(navigation[programs][0], "Programs")
        self.assertEqual(navigation[votes], ("Votes", False))
        self.assertEqual(navigation[comments], ("Comments", False))

        self.staff.user_permissions.add(
            Permission.objects.get(content_type__app_label="vote", codename="view_vote"),
            Permission.objects.get(content_type__app_label="core", codename="view_comment"),
        )
        navigation = self.sidebar()
        self.assertEqual(navigation[votes], ("Votes", True))
        self.assertEqual(navigation[comments], ("Comments", True))

    def test_comments_list_shows_preview_post_and_username(self):
        self.staff.user_permissions.add(Permission.objects.get(codename="view_comment"))
        self.client.force_login(self.staff)
        comments = self.client.get(reverse("admin:core_comment_changelist"))
        self.assertContains(comments, "&lt;b&gt;Nice work&lt;/b&gt; Long comment.")
        self.assertContains(comments, "…")
        self.assertContains(comments, "Evening soundscape")
        self.assertContains(comments, "local-listener")
        self.assertNotContains(comments, self.author.email)
        self.assertNotContains(comments, 'aria-label="Anonymous account"')
        self.assertNotContains(comments, "NOT IN THE PREVIEW")
        self.assertContains(
            self.client.get(reverse("admin:core_comment_change", args=[self.comment.pk])),
            "NOT IN THE PREVIEW",
        )

    def test_guest_username_has_an_anonymous_icon_without_showing_email(self):
        guest = User.objects.create_user(
            username="quiet-bird", email="test-guest@anon.cosound.ca"
        )
        Comment.objects.create(post=self.comment.post, user=guest, body="Guest comment")
        self.staff.user_permissions.add(Permission.objects.get(codename="view_comment"))
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin:core_comment_changelist"))
        self.assertContains(response, "quiet-bird")
        self.assertContains(response, 'aria-label="Anonymous account"', count=1)
        self.assertNotContains(response, guest.email)
