import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import SESSION_KEY
from django.core.cache import cache
from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from core.models import Listener, User
from login.limits import SEND_PER_IP, VERIFY_PER_IP
from login.utils import CodeResult, check_login_code, send_login_code


class LoginCodeTests(TestCase):
    """Use real sessions, database cache and HTMX views. Mock mail delivery."""

    email = "listener@example.com"
    ip = "192.0.2.1"

    def setUp(self):
        task = patch("login.adapters.send_auth_email_task")
        self.enqueue = task.start().enqueue
        self.addCleanup(task.stop)
        generator = patch("login.adapters.secrets.randbelow", return_value=42)
        self.randbelow = generator.start()
        self.addCleanup(generator.stop)

    def post(self, name, client=None, ip=None, forwarded=None, **data):
        return (client or self.client).post(
            reverse(f"login:{name}"),
            data,
            HTTP_HX_REQUEST="true",
            REMOTE_ADDR=ip or self.ip,
            HTTP_X_FORWARDED_FOR=forwarded or "203.0.113.1",
        )

    def send(self, client=None, **kwargs):
        kwargs.setdefault("email", self.email)
        response = self.post("check_email", client, **kwargs)
        self.assertContains(response, 'name="code"')
        return response

    def verify(self, code="000042", client=None, **kwargs):
        return self.post("verify_code", client, code=code, **kwargs)

    def assert_signed_in(self, response, client=None):
        self.assertIn('"auth-success": true', response["HX-Trigger"])
        session = (client or self.client).session
        user = User.objects.get(pk=session[SESSION_KEY])
        self.assertEqual(user.email, self.email)
        self.assertTrue(Listener.objects.filter(user=user).exists())
        self.assertNotIn("login_challenge", session)
        self.assertNotIn("login_code_sent_at", session)
        self.assertNotIn("login_email", session)

    def assert_restart(self, response):
        self.assertEqual(response["HX-Trigger"], "login-cancel")
        self.assertNotContains(response, 'name="code"')
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertNotIn("login_challenge", self.client.session)

    def test_new_and_existing_user_receive_six_digits_and_can_sign_in(self):
        for client in (self.client, Client()):
            self.send(client, email=" Listener@Example.COM ")
            self.randbelow.assert_called_with(1_000_000)
            mail = self.enqueue.call_args.kwargs
            self.assertEqual(mail["to_email"], self.email)
            self.assertIn("000042", mail["body"])
            self.assertNotIn("login_code", client.session)
            challenge = client.session["login_challenge"]
            self.assert_signed_in(self.verify(client=client), client)
            self.assertIsNone(cache.get(challenge))
        self.assertEqual(User.objects.filter(email=self.email).count(), 1)
        self.assertEqual(self.enqueue.call_count, 2)

    def test_expires_at_ten_minutes_even_if_the_cache_still_has_the_code(self):
        self.send()
        sent = self.client.session["login_code_sent_at"]
        with patch("login.utils.time.time", return_value=sent + 600):
            response = self.verify()
        self.assertContains(response, "Login session expired.")
        self.assert_restart(response)

    def test_four_wrong_attempts_still_allow_a_correct_code_before_expiry(self):
        self.send()
        sent = self.client.session["login_code_sent_at"]
        for code in ("", "123456", "０１２３４５", "1234567"):
            self.assertContains(self.verify(code), "Invalid code.")
        with patch("login.utils.time.time", return_value=sent + 599.9):
            self.assert_signed_in(self.verify())

    def test_fifth_wrong_attempt_discards_code_even_for_stale_session_copies(self):
        self.send()
        snapshot = dict(self.client.session)
        for _ in range(4):
            self.assertContains(self.verify("000001"), "Invalid code.")
        response = self.verify("000001")
        self.assertContains(response, "Too many incorrect attempts.")
        self.assert_restart(response)
        session = self.client.session
        session.update(snapshot)
        session.save()
        self.assert_restart(self.verify())
        self.randbelow.return_value = 43
        self.send()
        self.assert_signed_in(self.verify("000043"))

    def test_legacy_code_without_a_challenge_cannot_log_in(self):
        self.send()
        session = self.client.session
        session.pop("login_challenge")
        session["login_code"] = "000042"
        session.save()
        self.assert_restart(self.verify())
        self.assertNotIn("login_code", self.client.session)

    def test_missing_account_does_not_disclose_account_status(self):
        self.send()
        User.objects.get(email=self.email).delete()
        response = self.verify()
        self.assert_restart(response)
        self.assertContains(response, "Login session expired.")
        self.assertNotContains(response, "No account")

    def test_cancel_consumes_the_pending_code(self):
        self.send()
        challenge = self.client.session["login_challenge"]
        self.post("cancel_code")
        self.assertIsNone(cache.get(challenge))
        self.assert_restart(self.verify())

    def test_resend_cooldown_replacement_and_fresh_guess_budget(self):
        self.send()
        sent = self.client.session["login_code_sent_at"]
        old_challenge = self.client.session["login_challenge"]
        for _ in range(4):
            self.verify("000001")
        with patch("login.utils.time.time", return_value=sent + 29):
            self.assertContains(self.post("resend_code"), "still works")
            self.assertContains(self.send(), "still works")
        self.enqueue.assert_called_once()
        self.randbelow.return_value = 43
        with patch("login.utils.time.time", return_value=sent + 30):
            self.assertContains(self.post("resend_code"), "A new code is on its way")
            self.assertIsNone(cache.get(old_challenge))
            self.assertContains(self.verify("000042"), "Invalid code.")
            self.assert_signed_in(self.verify("000043"))
        self.assertEqual(self.enqueue.call_count, 2)

    def test_failed_resend_preserves_a_live_code(self):
        self.send()
        sent = self.client.session["login_code_sent_at"]
        self.enqueue.side_effect = RuntimeError("unavailable")
        with patch("login.utils.time.time", return_value=sent + 31):
            self.assertContains(self.post("resend_code"), "Failed to send login code.")
            self.assert_signed_in(self.verify())

    def test_evicted_code_is_not_advertised_as_usable_during_cooldown(self):
        self.send()
        cache.delete(self.client.session["login_challenge"])
        self.assert_restart(self.post("resend_code"))
        self.enqueue.assert_called_once()

    def test_failed_resend_after_expiry_unlocks_email_entry(self):
        self.send()
        sent = self.client.session["login_code_sent_at"]
        self.enqueue.side_effect = RuntimeError("unavailable")
        with patch("login.utils.time.time", return_value=sent + 600):
            self.assert_restart(self.post("resend_code"))

    def test_send_limit_follows_email_across_ips_sessions_and_resends(self):
        start = time.time()
        with patch("login.utils.time.time", return_value=start):
            self.send()
            for i in range(4):
                self.send(Client(), ip=f"192.0.2.{i + 2}")
        with patch("login.utils.time.time", return_value=start + 31):
            self.assertContains(self.post("resend_code"), "Too many code requests.")
            self.assert_signed_in(self.verify())
        with patch("login.utils.time.time", return_value=start + 3599):
            blocked = self.post("check_email", Client(), email=self.email.upper())
            self.assertContains(blocked, "Too many code requests.")
            self.assertEqual(blocked["HX-Trigger"], "login-cancel")
        self.assertEqual(self.enqueue.call_count, 5)
        with patch("login.utils.time.time", return_value=start + 3600):
            self.send(Client())
        self.assertEqual(self.enqueue.call_count, 6)

    def test_send_ip_limit_ignores_forwarded_headers_and_precedes_signup(self):
        limit = SEND_PER_IP[0]
        for i in range(limit):
            self.send(
                Client(), email=f"user{i}@example.com", forwarded=f"203.0.113.{i % 250}"
            )
        blocked = self.post("check_email", email=self.email, forwarded="203.0.113.99")
        self.assertContains(blocked, "Too many code requests.")
        self.assertFalse(User.objects.filter(email=self.email).exists())
        self.assertEqual(self.enqueue.call_count, limit)
        self.send(ip="192.0.2.2")
        self.assertEqual(self.enqueue.call_count, limit + 1)

    def test_verify_email_limit_follows_sessions_across_different_ips(self):
        for ip in ("192.0.2.2", "192.0.2.3"):
            client = Client()
            self.send(client, ip=ip)
            for _ in range(5):
                self.verify("000001", client, ip=ip)
        self.send(email=self.email.upper())
        self.assertContains(self.verify(), "Too many attempts.")
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_verify_ip_limit_follows_sessions_and_ignores_forwarded_headers(self):
        # Each code allows five guesses, so spread the IP budget over sessions.
        self.assertEqual(VERIFY_PER_IP[0] % 5, 0)
        for i in range(VERIFY_PER_IP[0] // 5):
            client = Client()
            self.send(client, email=f"user{i}@example.com")
            for _ in range(5):
                self.verify("000001", client, forwarded=f"203.0.113.{i % 250}")
        self.send()
        self.assertContains(self.verify(forwarded="203.0.113.99"), "Too many attempts.")
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assert_signed_in(self.verify(ip="192.0.2.2"))

        guest = Client()
        response = self.post("login_anonymously", guest)
        self.assertIn('"auth-success": true', response["HX-Trigger"])
        user = User.objects.get(pk=guest.session[SESSION_KEY])
        self.assertTrue(user.is_anonymous_account)


class ConcurrentLoginTests(TransactionTestCase):
    def test_simultaneous_guesses_share_the_same_five_attempts(self):
        if connection.vendor != "postgresql":
            self.skipTest("Concurrency test for the PostgreSQL database cache.")

        email = "concurrent@example.com"
        request = SimpleNamespace(session={}, META={"REMOTE_ADDR": "192.0.2.101"})
        with (
            patch("login.adapters.secrets.randbelow", return_value=42),
            patch("login.adapters.UnifiedLoginAdapter.send_mail"),
        ):
            send_login_code(request, email)

        start = threading.Barrier(6)

        def guess(i):
            try:
                snapshot = SimpleNamespace(
                    session=request.session.copy(),
                    META={"REMOTE_ADDR": f"192.0.2.{110 + i}"},
                )
                start.wait(timeout=10)
                return check_login_code(snapshot, email, "000001")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(guess, range(6)))
        self.assertCountEqual(
            results,
            [CodeResult.INVALID] * 4 + [CodeResult.EXHAUSTED, CodeResult.EXPIRED],
        )
        self.assertEqual(check_login_code(request, email, "000042"), CodeResult.EXPIRED)
