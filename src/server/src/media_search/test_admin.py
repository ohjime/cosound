import base64
import hashlib
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import User

from . import oauth
from .models import FreesoundConnection, MediaImport
from .transport import ProviderError


@override_settings(
    FREESOUND_ENABLED=True, FREESOUND_CLIENT_ID="test-client", FREESOUND_CLIENT_SECRET="test-secret",
)
class ProviderAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="owner", email="owner@example.org", is_staff=True, is_superuser=True,
        )
        self.client.force_login(self.admin)
        self.panel = reverse("admin:media_search_freesoundconnection_changelist")
        self.connect = reverse("admin:media_search_freesound_connect")
        self.callback = reverse("admin:media_search_freesound_callback")
        self.disconnect = reverse("admin:media_search_freesound_disconnect")
        self.exchange = self.enterContext(patch("media_search.oauth.get_json"))
        self.exchange.return_value = {
            "access_token": "test-access", "refresh_token": "test-refresh", "expires_in": 3600,
        }

    def start(self):
        response = self.client.post(self.connect, secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("https://freesound.org/apiv2/oauth2/authorize/?"))
        self.assertNotIn("test-secret", response.url)
        return {key: value[0] for key, value in parse_qs(urlsplit(response.url).query).items()}

    def test_pkce_success_rotation_disconnect_and_no_token_in_response(self):
        params = self.start()
        self.assertEqual(params["client_id"], "test-client")
        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertEqual(params["redirect_uri"], "https://testserver" + self.callback)
        request = {"state": params["state"], "code": "mock-grant"}
        response = self.client.get(self.callback, request, secure=True)
        self.assertRedirects(response, self.panel, fetch_redirect_response=False)
        form = self.exchange.call_args.kwargs["form"]
        challenge = hashlib.sha256(form["code_verifier"].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(challenge).decode().rstrip("="), params["code_challenge"])
        self.assertEqual(form["redirect_uri"], params["redirect_uri"])
        self.assertEqual(form["code"], "mock-grant")
        self.assertTrue(oauth.connected())
        self.assertEqual(oauth.access_token(), "test-access")
        self.client.get(self.callback, request, secure=True)  # consumed state
        self.exchange.assert_called_once()
        page = self.client.get(self.panel, secure=True)
        self.assertContains(page, "Disconnect and remove stored credentials")
        for secret in ("test-access", "test-refresh", "test-secret", form["code_verifier"]):
            self.assertNotContains(page, secret)
            self.assertNotIn(secret, str(dict(self.client.session)))
        FreesoundConnection.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.exchange.return_value = {
            "access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 600,
        }
        self.assertEqual(oauth.access_token(), "new-access")
        self.assertEqual(self.exchange.call_args.kwargs["form"]["refresh_token"], "test-refresh")
        self.assertEqual(FreesoundConnection.objects.get().refresh_token, "new-refresh")
        self.client.post(self.disconnect, secure=True)
        self.assertFalse(oauth.connected())
        with self.assertRaisesRegex(ProviderError, "superuser"):
            oauth.access_token()

    def test_denial_wrong_state_and_insecure_admin_never_exchange_codes(self):
        self.assertRedirects(self.client.post(self.connect), self.panel, fetch_redirect_response=False)
        for fields in ({"state": "wrong"}, {"error": "access_denied"}, {"code": ""}):
            request = {"state": self.start()["state"], "code": "mock-grant", **fields}
            self.client.get(self.callback, request, secure=True)
        self.exchange.assert_not_called()
        self.assertFalse(oauth.connected())

    def test_superuser_only_post_and_csrf(self):
        self.assertEqual(self.client.get(self.connect).status_code, 405)
        self.assertEqual(self.client.get(self.disconnect).status_code, 405)
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.admin)
        for url in (self.connect, self.disconnect):
            self.assertEqual(guarded.post(url, secure=True).status_code, 403)
        self.client.force_login(User.objects.create_user(username="staff", email="staff@example.org", is_staff=True))
        for url in (self.panel, self.callback, reverse("admin:media_search_mediaimport_changelist")):
            self.assertEqual(self.client.get(url, secure=True).status_code, 403)
        for url in (self.connect, self.disconnect):
            self.assertEqual(self.client.post(url, secure=True).status_code, 403)
        self.exchange.assert_not_called()

    @override_settings(FREESOUND_ENABLED=False)
    def test_disabled_provider_hides_connection_but_preserves_licence_review(self):
        self.assertEqual(self.client.get(self.panel).status_code, 404)
        for license in ("by", "by-nc"):
            MediaImport.objects.create(
                provider="freesound", provider_id=license, creator=f"Maker {license} only",
                license=license, attribution="Example", source_url="https://example.org/",
                license_url=f"https://creativecommons.org/licenses/{license}/4.0/",
            )
        response = self.client.get(reverse("admin:media_search_mediaimport_changelist"), {
            "license__exact": "by-nc",
        })
        self.assertContains(response, "Maker by-nc only")
        self.assertNotContains(response, "Maker by only")
