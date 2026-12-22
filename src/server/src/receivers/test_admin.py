import re
from uuid import uuid4

from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import Manager, Player, User
from receivers.models import LegacyTokenUse, Receiver, token_digest


@override_settings(
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class ReceiverAdminTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="operator", is_staff=True)
        self.user.user_permissions.add(Permission.objects.get(codename="change_player"))
        manager = Manager.objects.create(user=self.user, name="Operator")
        self.player = Player.objects.create(manager=manager, name="Room")
        self.change = reverse("admin:core_player_change", args=[self.player.pk])
        self.issue = reverse("admin:core_player_provision_receiver", args=[self.player.pk])
        self.rotate = reverse("admin:core_player_regenerate_token", args=[self.player.pk])
        self.client.force_login(self.user)

    def revoke_url(self, receiver):
        return reverse("admin:core_player_revoke_receiver", args=[self.player.pk, receiver.pk])

    @override_settings(RECEIVER_LEGACY_TOKENS_ENABLED=False)
    def test_provision_once_list_and_revoke_with_player_change_permission_and_csrf(self):
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.user)
        page = self.client.get(self.change)
        self.assertContains(page, self.issue)
        self.assertContains(page, "disabled</strong>")
        self.assertNotContains(page, "make player")
        csrf = self.client.cookies["csrftoken"].value
        response = self.client.post(self.issue, {"name": "North <Pi>", "csrfmiddlewaretoken": csrf})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(response, "make player run=remote")
        self.assertContains(response, "make player run=remote token=")
        self.assertNotContains(response, "read -rsp")
        self.assertNotContains(response, self.player.token)
        self.assertNotContains(response, "<script")
        self.assertContains(response, "North &lt;Pi&gt;")
        receiver = self.player.receivers.get()
        key, = re.findall(r'<code class="token">make player run=remote token=([a-zA-Z0-9_-]{43})</code>', response.content.decode())
        self.assertEqual(token_digest(key), receiver.token_hash)
        self.assertContains(response, key, count=1)
        self.assertNotIn(key, str(self.client.session.items()))
        self.assertNotIn(key, str(LogEntry.objects.values()))
        receiver.instance_id = uuid4()
        receiver.last_seen_at = timezone.now()
        receiver.save()
        legacy = LegacyTokenUse.objects.create(player=self.player)
        panel = self.client.get(self.change)
        self.assertNotContains(panel, key)
        self.assertNotContains(panel, receiver.token_hash)
        self.assertContains(panel, receiver.token_prefix)
        self.assertContains(panel, str(receiver.instance_id))
        self.assertContains(panel, receiver.last_seen_at.strftime("%Y-%m-%d %H:%M:%S"))
        self.assertContains(panel, legacy.last_used_at.strftime("%Y-%m-%d %H:%M:%S"))
        revoke = self.revoke_url(receiver)
        self.assertContains(panel, revoke)
        self.assertEqual(self.client.post(revoke, {"csrfmiddlewaretoken": csrf}).status_code, 302)
        receiver.refresh_from_db()
        self.assertIsNotNone(receiver.revoked_at)
        self.assertNotContains(self.client.get(self.change), revoke)
        self.assertEqual(Player.objects.get(pk=self.player.pk).token, self.player.token)

    def test_mutations_require_post_change_permission_and_csrf(self):
        receiver, _ = Receiver.provision(player=self.player, name="Lobby")
        viewer = User.objects.create_user(username="viewer", email="viewer@example.com", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_player"))
        denied = Client()
        denied.force_login(viewer)
        self.assertNotContains(denied.get(self.change), self.issue)
        no_csrf = Client(enforce_csrf_checks=True)
        no_csrf.force_login(self.user)
        for url in (self.issue, self.revoke_url(receiver), self.rotate):
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(denied.post(url, {"name": "Pi"}).status_code, 403)
            self.assertEqual(no_csrf.post(url, {"name": "Pi"}).status_code, 403)
        self.assertEqual(self.player.receivers.count(), 1)
        self.assertIsNone(self.player.receivers.get().revoked_at)
        self.assertEqual(Player.objects.get(pk=self.player.pk).token, self.player.token)

    def test_revoke_is_scoped_to_player_and_provision_validates_name(self):
        other = Player.objects.create(manager=self.player.manager, name="Other")
        receiver, _ = Receiver.provision(player=other, name="South Pi")
        self.assertEqual(self.client.post(self.revoke_url(receiver)).status_code, 404)
        receiver.refresh_from_db()
        self.assertIsNone(receiver.revoked_at)
        for name in ("   ", "x" * 81):
            self.client.post(self.issue, {"name": name})
        self.assertFalse(self.player.receivers.exists())

    @override_settings(RECEIVER_LEGACY_TOKENS_ENABLED=True)
    def test_legacy_mode_also_prefers_provisioning_and_keeps_vote_rotation_separate(self):
        page = self.client.get(self.change)
        self.assertContains(page, self.issue)
        self.assertContains(page, "enabled</strong>")
        self.assertNotContains(page, "make player")
        receiver, _ = Receiver.provision(player=self.player, name="Lobby")
        self.assertEqual(self.client.post(self.rotate).status_code, 302)
        self.assertNotEqual(Player.objects.get(pk=self.player.pk).token, self.player.token)
        receiver.refresh_from_db()
        self.assertIsNone(receiver.revoked_at)
