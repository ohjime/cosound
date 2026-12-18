import base64
import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.db import connection, connections
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from ninja.errors import HttpError

from app.api import PlayerRateThrottle
from core.models import Manager, Player, Prediction, Sound, SpatialSpeaker, User
from receivers.models import LegacyTokenUse, Receiver
from vote.links import vote_key


@override_settings(
    RECEIVER_LEGACY_TOKENS_ENABLED=True,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class ReceiverAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        manager = Manager.objects.create(user=User.objects.create_user(username="operator"), name="Manager")
        cls.player = Player.objects.create(manager=manager, name="Studio")
        sound = Sound.objects.create(
            title="Rain", published=True, file="sounds/rain.wav", embeddings=[0] * 5,
        )
        cls.player.program.collection.add(sound)
        playing = Prediction.new()
        playing.add_layer(sound.pk, 0.5)
        cls.player.update(playing)

    def setUp(self):
        self.receiver, self.key = Receiver.provision(player=self.player, name="North Pi")
        self.instance = uuid4()

    def presence(self, key, instance, channels=(0, 1)):
        return self.client.post(
            "/api/spatial/presence",
            {"instance_id": str(instance), "name": "North", "channels": channels},
            content_type="application/json", HTTP_X_API_KEY=key,
        )

    def responses(self, key):
        for endpoint in ("manifest", "cosound", "player"):
            yield self.client.get("/api/" + endpoint, HTTP_X_API_KEY=key)
        yield self.presence(key, self.instance)

    def test_only_digest_and_prefix_are_stored(self):
        self.receiver.refresh_from_db()
        self.assertRegex(self.key, r"^[a-zA-Z0-9_-]{43}$")
        self.assertEqual(len(base64.urlsafe_b64decode(self.key + "=")), 32)
        self.assertEqual(self.receiver.token_hash, hashlib.sha256(self.key.encode()).hexdigest())
        self.assertEqual(self.receiver.token_prefix, self.key[:8])
        self.assertNotIn(self.key, str(vars(self.receiver)))
        self.assertNotIn(self.key, str(self.receiver))
        self.assertIsNone(self.receiver.last_seen_at)

    def test_all_endpoints_preserve_payload_and_rate_limit_per_player(self):
        legacy = list(self.responses(self.player.token))
        self.assertIsNotNone(self.player.legacy_token_use.last_used_at)
        with self.settings(RECEIVER_LEGACY_TOKENS_ENABLED=False):
            current = list(self.responses(self.key))
        for old, new in zip(legacy, current, strict=True):
            self.assertEqual(old.status_code, 200)
            self.assertEqual(new.status_code, 200)
            self.assertEqual(new.json(), old.json())
            self.assertNotIn(self.key.encode(), new.content)
            self.assertEqual(new.wsgi_request.auth, self.player)
            self.assertEqual(new.wsgi_request.receiver, self.receiver)
            self.assertIsNone(old.wsgi_request.receiver)
        self.assertEqual(current[-1].json(), {"ok": True})
        self.receiver.refresh_from_db()
        self.assertIsNotNone(self.receiver.last_seen_at)
        throttle = PlayerRateThrottle("1/m")
        _, other_key = Receiver.provision(player=self.player, name="South Pi")
        other = self.client.get("/api/player", HTTP_X_API_KEY=other_key)
        self.assertEqual(len({
            throttle.get_cache_key(response.wsgi_request)
            for response in (current[0], legacy[0], other)
        }), 1)

    def test_revocation_is_individual_and_all_endpoints_reject_it(self):
        _, other_key = Receiver.provision(player=self.player, name="South Pi")
        self.receiver.revoke()
        for response in self.responses(self.key):
            self.assertEqual(response.status_code, 401)
        self.assertFalse(SpatialSpeaker.objects.exists())
        self.assertEqual(self.client.get("/api/player", HTTP_X_API_KEY=other_key).status_code, 200)
        self.assertFalse(LegacyTokenUse.objects.exists())

    def test_legacy_usage_advances_only_on_authenticated_legacy_requests(self):
        self.client.get("/api/player", HTTP_X_API_KEY=self.player.token)
        first = LegacyTokenUse.objects.get(player=self.player).last_used_at
        self.client.get("/api/player", HTTP_X_API_KEY=self.key)
        self.client.get("/api/player", HTTP_X_API_KEY=secrets.token_hex(32))
        self.assertEqual(LegacyTokenUse.objects.get(player=self.player).last_used_at, first)
        self.client.get("/api/cosound", HTTP_X_API_KEY=self.player.token)
        self.assertGreater(LegacyTokenUse.objects.get(player=self.player).last_used_at, first)

    def test_vote_link_cannot_authenticate_a_receiver_even_during_cutover(self):
        for response in self.responses(vote_key(self.player)):
            self.assertEqual(response.status_code, 401)
        self.assertFalse(LegacyTokenUse.objects.exists())

    @override_settings(RECEIVER_LEGACY_TOKENS_ENABLED=False)
    def test_cutover_rejects_every_legacy_endpoint_but_keeps_printed_links(self):
        for response in self.responses(self.player.token):
            self.assertEqual(response.status_code, 401)
        url = self.player.program.get_absolute_url()
        self.assertNotIn(self.player.token, url)
        for page in (self.client.get(url), self.client.get("/vote/", {"player": self.player.token})):
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.context["player"], self.player)
        self.assertFalse(LegacyTokenUse.objects.exists())

    def test_first_valid_presence_binds_and_conflict_cannot_change_outputs(self):
        self.assertEqual(self.presence(self.key, uuid4(), [True]).status_code, 422)
        self.assertEqual(self.presence(self.key, self.instance).status_code, 200)
        self.assertEqual(self.presence(self.key, self.instance, [0]).status_code, 200)
        self.assertEqual(self.presence(self.key, uuid4()).status_code, 403)
        self.receiver.refresh_from_db()
        self.assertEqual(self.receiver.instance_id, self.instance)
        self.assertEqual(SpatialSpeaker.objects.filter(linked=True).get().instance_id, self.instance)
        self.assertFalse(SpatialSpeaker.objects.exclude(instance_id=self.instance).exists())

    def test_binding_rolls_back_if_registration_fails(self):
        with patch("app.api.register_outputs", side_effect=HttpError(409, "Registration failed")):
            self.assertEqual(self.presence(self.key, uuid4()).status_code, 409)
        self.receiver.refresh_from_db()
        self.assertIsNone(self.receiver.instance_id)
        self.assertEqual(self.presence(self.key, self.instance).status_code, 200)

    def test_legacy_presence_still_serves_multiple_installations(self):
        for instance in (self.instance, uuid4()):
            self.assertEqual(self.presence(self.player.token, instance).status_code, 200)
        self.assertEqual(SpatialSpeaker.objects.filter(linked=True).count(), 4)
        self.receiver.refresh_from_db()
        self.assertIsNone(self.receiver.instance_id)
        self.assertIsNone(self.receiver.last_seen_at)

    def test_no_credentials_in_http_logs_or_authentication_sql(self):
        unknown = secrets.token_urlsafe(32)
        with CaptureQueriesContext(connection) as queries, self.assertLogs("django.request", "WARNING") as logs:
            for key in (self.key, self.player.token):
                self.assertEqual(self.client.get("/api/player", HTTP_X_API_KEY=key).status_code, 200)
            self.receiver.revoke()
            for key in (self.key, unknown):
                self.assertEqual(self.client.get("/api/player", HTTP_X_API_KEY=key).status_code, 401)
        for key in (self.key, self.player.token, unknown):
            self.assertFalse(any(key in query["sql"] for query in queries))
            self.assertFalse(any(key in line for line in logs.output))


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class ConcurrentPresenceTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    @patch("core.player_events.publish_player_changes")
    def test_competing_first_reports_bind_to_only_one_instance(self, publish):
        manager = Manager.objects.create(user=User.objects.create_user(username="manager"), name="Manager")
        player = Player.objects.create(manager=manager, name="Room")
        receiver, key = Receiver.provision(player=player, name="Pi")
        start = Barrier(2, timeout=5)

        def report(instance):
            try:
                start.wait()
                response = Client().post(
                    "/api/spatial/presence",
                    {"instance_id": str(instance), "name": "Pi", "channels": [0]},
                    content_type="application/json", HTTP_X_API_KEY=key,
                )
                return response.status_code, instance
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(report, [uuid4(), uuid4()]))
        self.assertEqual(set(results), {200, 403})
        receiver.refresh_from_db()
        self.assertEqual(receiver.instance_id, results[200])
        self.assertEqual(SpatialSpeaker.objects.get().instance_id, results[200])
