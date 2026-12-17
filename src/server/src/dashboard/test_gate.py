import re
from unittest.mock import patch

from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import Listener, Manager, Player, User
from login.utils import CODE_LIFETIME_SECONDS, MAX_ATTEMPTS
from .gate import SESSION_KEY as GATE_KEY


@override_settings(OPERATOR_DASHBOARD_ENABLED=True)
class ManagerGateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="host", email="Owner@example.org")
        cls.other = User.objects.create_user(username="visitor", email="visitor@example.org")
        cls.player = Player.objects.create(
            name="Hall", manager=Manager.objects.create(name="Host", user=cls.owner),
        )
        cls.index = reverse("dashboard:index")
        cls.page = reverse("dashboard:player", args=[cls.player.pk])
        cls.send = reverse("dashboard:login", args=[cls.player.pk])
        cls.verify = reverse("dashboard:verify", args=[cls.player.pk])
        cls.state = reverse("dashboard:state", args=[cls.player.pk])

    def setUp(self):
        self.enqueue = self.enterContext(patch("login.adapters.send_auth_email_task")).enqueue
        self.generator = self.enterContext(patch("login.adapters.secrets.randbelow", return_value=42))
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=10))

    def test_match_and_miss_give_identical_code_form_without_signup(self):
        def submit(email):
            response = self.client.post(self.send, {"email": email}, HTTP_HX_REQUEST="true")
            self.assertContains(response, "If that email manages this player, we've sent a 6-digit code.")
            self.assertContains(response, 'name="code"')
            self.assertNotContains(response, "<!DOCTYPE")
            self.assertNotContains(response, email)
            self.assertNotContains(response, self.owner.email)
            self.assertNotContains(response, self.player.name)
            self.assertNotContains(response, "000042")
            self.assertIn("no-store", response["Cache-Control"])
            return re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", response.content.decode())

        missing = submit("new@example.org")
        self.assertContains(self.client.post(self.verify, {"code": "999999"}), "Invalid code.")
        self.assertEqual(missing, submit(self.other.email))
        self.client.post(self.verify, {"code": "000042"})
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.enqueue.assert_not_called()
        self.assertEqual(missing, submit(self.owner.email.lower()))
        self.enqueue.assert_called_once()
        self.assertEqual(User.objects.count(), 2)
        self.assertFalse(Listener.objects.exists())

    @patch("login.limits.SEND_PER_EMAIL", (1, 3600))
    def test_failed_delivery_still_consumes_budget_and_cannot_sign_in(self):
        self.enqueue.side_effect = RuntimeError("queue unavailable")
        with self.assertLogs("dashboard.gate", level="ERROR"):
            response = self.client.post(self.send, {"email": self.owner.email})
        self.assertContains(response, "If that email manages this player, we've sent a 6-digit code.")
        self.assertContains(response, 'name="code"')
        self.client.post(self.verify, {"code": "000042"})
        self.assertNotIn(SESSION_KEY, self.client.session)
        blocked = Client().post(self.send, {"email": self.owner.email})
        self.assertContains(blocked, "Too many code requests.")

    def test_player_ids_are_bounded_and_missing_players_have_no_gate(self):
        for player_id in (0, 2**63, self.player.pk + 1):
            url = reverse("dashboard:player", args=[player_id])
            self.assertEqual(self.client.get(url).status_code, 404)
        url = reverse("dashboard:login", args=[2**63])
        self.assertEqual(self.client.post(url, {"email": self.owner.email}).status_code, 404)
        self.enqueue.assert_not_called()

    def test_plain_form_only_accepts_the_original_player_and_clears_challenge(self):
        response = self.client.post(self.send, {"email": " OWNER@EXAMPLE.ORG ", "next": "//example.org"})
        self.assertContains(response, "<!DOCTYPE")
        self.assertContains(response, f'action="{self.verify}"')
        self.assertEqual(self.enqueue.call_args.kwargs["to_email"], self.owner.email)
        self.assertIn("000042", self.enqueue.call_args.kwargs["body"])
        session = self.client.session
        challenge = session[GATE_KEY]["login_challenge"]
        self.assertNotIn("000042", str(session[GATE_KEY]))
        self.assertNotIn("login_challenge", session)
        self.assertNotIn("login_email", session)
        self.assertContains(self.client.post(reverse("dashboard:verify"), {"code": "000042"}), "expired")
        self.assertNotIn(SESSION_KEY, self.client.session)
        response = self.client.post(self.verify, {"code": "000042", "next": "//example.org"}, follow=True)
        self.assertEqual(response.redirect_chain, [(self.page, 302)])
        self.assertContains(response, 'data-dashboard-tab="playing"')
        self.assertEqual(self.client.session[SESSION_KEY], str(self.owner.pk))
        self.assertNotEqual(session.session_key, self.client.session.session_key)
        self.assertNotIn(GATE_KEY, self.client.session)
        self.assertIsNone(cache.get(challenge))
        self.assertContains(self.client.post(self.verify, {"code": "000042"}), "expired")

    def test_guest_voter_switches_only_after_verification(self):
        self.client.post(reverse("login:login_anonymously"), HTTP_HX_REQUEST="true")
        session = self.client.session
        guest = User.objects.get(pk=session[SESSION_KEY])
        self.assertTrue(guest.is_anonymous_account)
        for url in (self.index, self.page):
            response = self.client.get(url)
            self.assertContains(response, f"<strong>{guest.username}</strong>")
            self.assertNotContains(response, guest.email)
            self.assertContains(response, 'name="email"')
        self.client.post(self.send, {"email": self.owner.email}, HTTP_HX_REQUEST="true")
        self.assertEqual(self.client.get(self.state).status_code, 404)
        self.assertEqual(self.client.session[SESSION_KEY], str(guest.pk))
        response = self.client.post(self.verify, {"code": "000042"}, HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["HX-Redirect"], self.page)
        self.assertEqual(self.client.session[SESSION_KEY], str(self.owner.pk))
        self.assertFalse(Session.objects.filter(session_key=session.session_key).exists())
        self.assertNotIn(GATE_KEY, self.client.session)
        self.assertEqual(self.client.get(self.state).status_code, 200)

    def test_index_only_sends_to_users_who_manage_players_and_lists_all_theirs(self):
        manager = Manager.objects.create(name="Empty", user=self.other)
        self.client.force_login(self.other)
        send = reverse("dashboard:login")
        verify = reverse("dashboard:verify")
        self.assertContains(self.client.get(self.index), f'action="{send}"')
        self.assertContains(self.client.post(send, {"email": self.other.email}), 'name="code"')
        self.enqueue.assert_not_called()
        second = Player.objects.create(name="Gallery", manager=self.player.manager)
        private = Player.objects.create(name="Studio", manager=manager)
        self.client.post(send, {"email": self.owner.email})
        self.enqueue.assert_called_once()
        response = self.client.post(verify, {"code": "000042"}, follow=True)
        self.assertEqual(response.redirect_chain, [(self.index, 302)])
        self.assertContains(response, self.page)
        self.assertContains(response, reverse("dashboard:player", args=[second.pk]))
        self.assertNotContains(response, private.name)

    def test_recheck_after_transfer_and_disabled_account(self):
        self.client.post(self.send, {"email": self.owner.email})
        self.player.manager.user = self.other
        self.player.manager.save()
        self.assertContains(self.client.post(self.verify, {"code": "000042"}), "expired")
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.other.is_active = False
        self.other.save()
        self.client.post(self.send, {"email": self.other.email})
        self.enqueue.assert_called_once()
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_five_wrong_guesses_exhaust_a_code(self):
        self.client.post(self.send, {"email": self.owner.email})
        for _ in range(MAX_ATTEMPTS - 1):
            self.assertContains(self.client.post(self.verify, {"code": "000043"}), "Invalid code.")
        response = self.client.post(self.verify, {"code": "000043"})
        self.assertContains(response, "Too many incorrect attempts.")
        self.assertNotContains(response, 'name="code"')
        self.assertNotIn(GATE_KEY, self.client.session)
        self.assertContains(self.client.post(self.verify, {"code": "000042"}), "expired")
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_expiry_and_resend(self):
        self.client.post(self.send, {"email": self.owner.email})
        sent = self.client.session[GATE_KEY]["login_code_sent_at"]
        self.client.post(self.send, {"resend": "1"})
        self.enqueue.assert_called_once()
        with patch("login.utils.time.time", return_value=sent + 31):
            self.generator.return_value = 43
            self.client.post(self.send, {"resend": "1"})
            self.assertEqual(self.enqueue.call_count, 2)
            self.assertContains(self.client.post(self.verify, {"code": "000042"}), "Invalid code.")
        with patch("login.utils.time.time", return_value=sent + 31 + CODE_LIFETIME_SECONDS):
            self.assertContains(self.client.post(self.verify, {"code": "000043"}), "expired")
        self.assertNotIn(GATE_KEY, self.client.session)
        self.assertNotIn(SESSION_KEY, self.client.session)

    @patch("login.limits.SEND_PER_EMAIL", (1, 3600))
    @patch("login.limits.SEND_PER_IP", (1, 600))
    def test_miss_spends_both_send_budgets_across_sessions(self):
        self.client.post(self.send, {"email": self.other.email})
        ip = Client().post(self.send, {"email": self.owner.email})
        self.assertContains(ip, "Too many code requests.")
        email = Client().post(self.send, {"email": self.other.email.upper()}, REMOTE_ADDR="192.0.2.10")
        self.assertContains(email, "Too many code requests.")
        self.enqueue.assert_not_called()

    @patch("login.limits.VERIFY_PER_EMAIL", (1, 600))
    @patch("login.limits.VERIFY_PER_IP", (1, 600))
    def test_both_verify_limits_apply_even_to_misses(self):
        self.client.post(self.send, {"email": self.other.email})
        self.client.post(self.verify, {"code": "000041"})
        self.assertContains(self.client.post(self.verify, {"code": "000042"}, REMOTE_ADDR="192.0.2.10"),
                            "Too many attempts.")
        fresh = Client()
        fresh.post(self.send, {"email": self.owner.email})
        self.assertContains(fresh.post(self.verify, {"code": "000042"}), "Too many attempts.")
        self.assertNotIn(SESSION_KEY, fresh.session)

    def test_site_login_cannot_resend_or_verify_a_dashboard_challenge(self):
        self.client.post(self.send, {"email": self.owner.email})
        for name in ("login:resend_code", "login:verify_code"):
            response = self.client.post(reverse(name), {"code": "000042"}, HTTP_HX_REQUEST="true")
            self.assertContains(response, "expired")
        self.enqueue.assert_called_once()
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertRedirects(self.client.post(self.verify, {"code": "000042"}), self.page)

    def test_csrf_on_both_steps(self):
        client = Client(enforce_csrf_checks=True)
        client.get(self.page)
        self.assertEqual(client.post(self.send, {"email": self.owner.email}).status_code, 403)
        self.enqueue.assert_not_called()
        csrf = client.cookies["csrftoken"].value
        client.post(self.send, {"email": self.owner.email}, HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(client.post(self.verify, {"code": "000042"}).status_code, 403)
        self.assertNotIn(SESSION_KEY, client.session)
        self.assertRedirects(client.post(self.verify, {"code": "000042"}, HTTP_X_CSRFTOKEN=csrf), self.page)

    @override_settings(OPERATOR_DASHBOARD_ENABLED=False)
    def test_disabled_before_send_or_verify(self):
        for url in (self.send, self.verify, reverse("dashboard:login"), reverse("dashboard:verify")):
            self.assertEqual(self.client.post(url, {"email": self.owner.email}).status_code, 404)
        self.enqueue.assert_not_called()
