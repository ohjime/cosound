"""No credentials or traffic. Exercise both sources through the normal card maker."""

import json
from contextlib import contextmanager
from unittest.mock import call, patch
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.files.storage import InMemoryStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import Manager, Player, Sound, User
from core.validators import SOUND_MAX_BYTES
from dashboard.views_playing import _expected
from library.test_new_sounds import png_upload, stored_audio, tone_upload

from .models import MediaImport
from .providers import ProviderError


ART_ID = "592d713b-ecfa-4a53-a8ee-5c93e903f701"


def metadata(provider, provider_id):
    return {
        "provider": provider,
        "provider_id": provider_id,
        "creator": "Rain recorder" if provider == "freesound" else "Cloud photographer",
        "license": "by",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "source_url": f"https://example.org/{provider}/{provider_id}",
        "attribution": f"Rain & clouds <{provider}>",
    }


@contextmanager
def original(provider, provider_id):
    with (tone_upload() if provider == "freesound" else png_upload()) as upload:
        yield upload, metadata(provider, provider_id)


@override_settings(
    OPERATOR_DASHBOARD_ENABLED=True, FREESOUND_ENABLED=True, OPENVERSE_ENABLED=True,
    FREESOUND_ALLOW_NONCOMMERCIAL=False, SOUND_MAX_SECONDS=180,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class MediaViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="source", email="source@example.org")
        cls.other = User.objects.create_superuser(username="staff", email="staff@example.org")
        cls.player = Player.objects.create(
            manager=Manager.objects.create(user=cls.user, name="Venue"), name="Atrium",
        )
        cls.foreign = Player.objects.create(
            manager=Manager.objects.create(user=cls.other, name="Elsewhere"), name="Lobby",
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=5))
        self.enterContext(patch("dashboard.state.dashboard_version", return_value=6))
        self.search = self.enterContext(patch("media_search.providers.search", return_value=[]))
        self.download = self.enterContext(patch("media_search.providers.import_media", side_effect=original))
        self.connected = self.enterContext(patch("media_search.oauth.connected", return_value=False))
        self.search_url = self.url("media-search")
        self.import_url = self.url("media-import")

    def url(self, route, *args, player=None):
        return reverse("dashboard:" + route, args=[(player or self.player).pk, *args])

    def create(self, route="media-import", **extra):
        data = {"expected": json.dumps(_expected(self.player)), "title": "Soft rain", **extra}
        response = self.client.post(self.url(route), data)
        self.player.refresh_from_db()
        return response

    def test_permission_flags_methods_csrf(self):
        query = {"provider": "freesound", "q": "rain"}
        self.assertEqual(self.client.post(self.search_url, query).status_code, 405)
        self.assertEqual(self.client.get(self.import_url).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.import_url, {"freesound_id": "42"}).status_code, 403)
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            self.assertEqual(self.client.get(self.search_url, query).status_code, 404)
            self.assertEqual(self.create(freesound_id="42").status_code, 404)
        with override_settings(FREESOUND_ENABLED=False):
            self.assertEqual(self.client.get(self.search_url, query).status_code, 404)
            self.assertEqual(self.create(freesound_id="42", openverse_id=ART_ID).status_code, 404)
        with override_settings(OPENVERSE_ENABLED=False):
            self.assertEqual(self.create(freesound_id="42", openverse_id=ART_ID).status_code, 404)
        for actor in (self.other, None):
            if actor:
                self.client.force_login(actor)
            else:
                self.client.logout()
            self.assertEqual(self.client.get(self.search_url, query).status_code, 404)
            self.assertEqual(self.create(freesound_id="42").status_code, 404)
        self.search.assert_not_called()
        self.download.assert_not_called()

    def test_disconnected_account_can_search_and_preview_with_limits(self):
        row = {
            "id": "42", "title": "Rain", "creator": "Recorder", "duration": 2.5,
            "preview_url": "https://example.org/preview.mp3", "license": "by",
        }
        self.search.return_value = [row]
        response = self.client.get(self.search_url, {
            "provider": "freesound", "q": " rain ", "license": "by", "min_duration": "1.25",
        })
        self.assertEqual(response.json(), {"results": [row], "import_available": False})
        self.assertIn("no-store", response["Cache-Control"])
        self.search.assert_called_once_with(
            "freesound", "rain", license="by", min_duration=1.25, max_duration=180,
        )
        self.search.return_value = []
        response = self.client.get(self.search_url, {"provider": "openverse", "q": "cloud", "license": "pdm"})
        self.assertEqual(response.json(), {"results": [], "import_available": True})
        self.search.assert_called_with("openverse", "cloud", license="pdm")
        self.connected.assert_called_once()
        self.download.assert_not_called()

    def test_openverse_previews_are_relayed_from_this_site(self):
        self.search.return_value = [{"id": ART_ID, "title": "Cloud", "license": "by",
                                     "preview_url": f"https://api.openverse.org/v1/images/{ART_ID}/thumb/"}]
        response = self.client.get(self.search_url, {"provider": "openverse", "q": "cloud"})
        preview = self.url("media-preview", ART_ID)
        self.assertEqual(response.json()["results"][0]["preview_url"], preview)
        with patch("media_search.providers.artwork_thumbnail", return_value=(b"webp", "image/webp")) as thumbnail:
            response = self.client.get(preview)
            self.assertEqual((response.status_code, response.content, response["Content-Type"]), (200, b"webp", "image/webp"))
            self.assertIn("sandbox", response["Content-Security-Policy"])
            thumbnail.assert_called_once_with(UUID(ART_ID))
            thumbnail.side_effect = ProviderError("Provider request limit reached.")
            self.assertEqual(self.client.get(preview).status_code, 502)
            with override_settings(OPENVERSE_ENABLED=False):
                self.assertEqual(self.client.get(preview).status_code, 404)
            self.client.force_login(self.other)
            self.assertEqual(self.client.get(self.url("media-preview", ART_ID, player=self.player)).status_code, 404)
            self.assertEqual(thumbnail.call_count, 2)
        self.assertEqual(self.client.get(preview.replace(ART_ID, "not-a-uuid")).status_code, 404)

    def test_bad_filters_and_source_ids_do_not_consume_quota(self):
        for data in (
            {"q": "   "}, {"q": "r" * 121}, {"license": "by-nc"},
            {"min_duration": "-1"}, {"max_duration": "nan"}, {"max_duration": "181"},
            {"min_duration": "5", "max_duration": "4"},
        ):
            response = self.client.get(self.search_url, {"provider": "freesound", "q": "rain", **data})
            self.assertEqual(response.status_code, 400)
            self.assertTrue(response.json()["error"])
        for data in (
            {}, {"freesound_id": "42", "file": tone_upload()}, {"openverse_id": ART_ID},
            {"freesound_id": "https://example.org/file"}, {"freesound_id": "42", "openverse_id": "invalid"},
            {"freesound_id": "42", "action": "publish"},
        ):
            self.assertEqual(self.create(**data).status_code, 400)
        self.assertEqual(self.create(freesound_id="42", expected="{}").status_code, 409)
        self.search.assert_not_called()
        self.download.assert_not_called()

    def test_both_originals_are_private_and_credited_independently_of_editable_fields(self):
        response = self.create(
            freesound_id="42", openverse_id=ART_ID, artist="Local ensemble",
            flavor="Rain on tin", tags="Rain\nrain\nField recording",
            trim_start="0.25", trim_end="2.75", loop_crossfade="0.5",
            license="cc0", creator="Spoofed", attribution="Spoofed",
        )
        self.assertEqual(response.status_code, 201, response.content[:250])
        self.assertEqual(self.download.call_args_list, [call("freesound", "42"), call("openverse", ART_ID)])
        result = response.json()
        sound = Sound.objects.get(pk=result["sound_id"])
        self.assertTrue(result["added"])
        self.assertEqual(sound.private_player, self.player)
        self.assertFalse(sound.published)
        self.assertEqual(sound.artist_name, "Local ensemble")
        self.assertEqual(sound.flavor, "Rain on tin")
        self.assertCountEqual(sound.tags.names(), ["Rain", "Field recording"])
        self.assertEqual(self.player.control_mode, "operator")
        self.assertEqual([item.sound_id for item in self.player.playing.layers], [sound.pk])
        self.assertEqual(sound.duration, 2.0)
        audio, rate = stored_audio(sound)
        self.assertEqual(len(audio), 2 * rate)
        self.assertNotIn(sound.file.name, response.content.decode())
        self.assertNotIn(sound.art.name, response.content.decode())
        self.assertEqual(result["sound"]["artwork_url"], self.url("library-media", sound.pk, "art"))
        self.assertEqual(result["sound"]["id"], sound.pk)
        self.assertEqual(sound.media_imports.count(), 2)
        self.assertEqual(sound.media_imports.get(provider="freesound").creator, "Rain recorder")
        self.assertEqual(sound.media_imports.get(provider="openverse").creator, "Cloud photographer")
        state = self.client.get(self.url("state")).json()
        self.assertCountEqual(state["mix"][0]["credits"], result["sound"]["credits"])
        for card in (self.client.get(result["card_url"]), self.client.get(self.url("library"))):
            self.assertContains(card, "data-media-credit", count=2)
            self.assertContains(card, "Rain recorder")
            self.assertContains(card, "Cloud photographer")
            self.assertContains(card, "Rain &amp; clouds &lt;freesound&gt;")
            self.assertContains(card, "Rain &amp; clouds &lt;openverse&gt;")
            self.assertContains(card, "https://creativecommons.org/licenses/by/4.0/")
            self.assertNotContains(card, "Spoofed")
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(result["card_url"]).status_code, 404)
        self.assertEqual(self.client.get(self.url("library-sound", sound.pk, player=self.foreign)).status_code, 404)
        self.assertNotContains(self.client.get(self.url("library", player=self.foreign)), "Rain recorder")

    def test_optional_artwork_or_audio_may_be_local_and_imports_may_be_saved_only(self):
        for fields, provider in (
            ({"freesound_id": "42"}, "freesound"),
            ({"freesound_id": "42", "art": png_upload()}, "freesound"),
            ({"openverse_id": ART_ID, "file": tone_upload()}, "openverse"),
        ):
            result = self.create(action="save", **fields)
            self.assertEqual(result.status_code, 201, result.content[:200])
            self.assertFalse(result.json()["added"])
            sound = Sound.objects.get(pk=result.json()["sound_id"])
            self.assertEqual(sound.media_imports.get().provider, provider)
            self.assertEqual(sound.artist_name, "Rain recorder" if provider == "freesound" else "Venue")
        self.assertFalse(self.player.playing)
        self.assertEqual(self.player.control_mode, "algorithm")

    def test_invalid_originals_do_not_reach_bake_even_when_trimmed(self):
        oversized = tone_upload()
        oversized.size = SOUND_MAX_BYTES + 1
        with patch("library.uploads.bake_sound") as bake, override_settings(SOUND_MAX_SECONDS=1):
            for upload in (oversized, tone_upload(), SimpleUploadedFile("rain.wav", b"broken")):
                @contextmanager
                def invalid(provider, provider_id):
                    with upload:
                        yield upload, metadata(provider, provider_id)

                self.download.side_effect = invalid
                response = self.create(freesound_id="42", trim_end="0.75")
                self.assertEqual(response.status_code, 400)
            bake.assert_not_called()
        self.assertFalse(MediaImport.objects.exists())
        self.assertFalse(self.player.private_sounds.exists())

    def test_provider_failure_and_disabled_flags_never_break_local_uploads(self):
        self.search.side_effect = self.download.side_effect = ProviderError("Provider unavailable. Try again.")
        query = {"provider": "freesound", "q": "rain"}
        self.assertContains(self.client.get(self.search_url, query), "Provider unavailable", status_code=400)
        self.assertContains(self.create(freesound_id="42"), "Provider unavailable", status_code=400)
        self.assertFalse(self.player.private_sounds.exists())
        for enabled in (False, True):
            with override_settings(FREESOUND_ENABLED=enabled, OPENVERSE_ENABLED=enabled):
                result = self.create(
                    "library-create", file=tone_upload(), artist="Manager credit", tags="Wind",
                )
                self.assertEqual(result.status_code, 201, result.content[:250])
                self.assertEqual(result.json()["sound"]["artist"], "Manager credit")
                self.assertEqual(result.json()["sound"]["tags"], "Wind")
                self.assertEqual(result.json()["sound"]["credits"], [])
        self.assertEqual(self.download.call_count, 1)
        self.assertEqual(self.search.call_count, 1)

    def test_rejected_mix_never_commits_a_sound_or_its_attribution(self):
        def reject(*args):
            self.assertEqual(MediaImport.objects.count(), 2)
            raise ValidationError("The mix is full.")

        with patch("dashboard.views_library._apply", side_effect=reject):
            response = self.create(freesound_id="42", openverse_id=ART_ID)
        self.assertContains(response, "The mix is full.", status_code=400)
        self.assertFalse(self.player.private_sounds.exists())
        self.assertFalse(MediaImport.objects.exists())
        self.assertFalse(self.player.playing)

    def test_concurrent_change_during_storage_rolls_back_files_and_attribution(self):
        written = []
        store = InMemoryStorage._save

        def concurrent(storage, name, content):
            Player.objects.filter(pk=self.player.pk).update(control_mode="operator")
            written.append(name)
            return store(storage, name, content)

        with patch.object(InMemoryStorage, "_save", concurrent):
            response = self.create(freesound_id="42", openverse_id=ART_ID)
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.json()["state"]["mix"])
        self.assertFalse(self.player.private_sounds.exists())
        self.assertFalse(MediaImport.objects.exists())
        self.assertEqual(len(written), 2)
        for name in written:
            self.assertFalse(default_storage.exists(name))
