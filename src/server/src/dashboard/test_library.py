"""Private card creation, playback and authorization across player boundaries."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from django.contrib import admin
from django.core.files.storage import InMemoryStorage, default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse

from storages.backends.s3 import S3Storage

from app.sound_links import private_storage_url
from core.admin import SoundResource
from core.eligibility import eligible_sounds
from core.forms import PlayerProgramForm, ProgramTrackReverbForm
from core.models import (
    Artist, Comment, Listener, Manager, Player, Prediction, Sound, SpatialRoom, User,
)
from core.player_events import publish_current_mix
from core.predict import Algorithm, random_predictor, stable_preference_predictor
from dashboard.state import build_player_state, edit_info as edit_info_for
from dashboard.views_playing import _expected
from library.test_new_sounds import png_upload, stored_audio, tone_upload
from receivers.models import Receiver


@override_settings(
    OPERATOR_DASHBOARD_ENABLED=True, RECEIVER_LEGACY_TOKENS_ENABLED=True,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class LibraryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="maker", email="a@example.org")
        cls.other = User.objects.create_superuser(username="staff", email="b@example.org")
        cls.player = Player.objects.create(
            manager=Manager.objects.create(user=cls.user, name="The venue"), name="Hall", bio="In the hall",
        )
        cls.foreign = Player.objects.create(
            manager=Manager.objects.create(user=cls.other, name="Other"), name="Lobby",
        )
        cls.public = Sound.objects.create(
            title="Rain", published=True, file="sounds/rain.flac", embeddings=[0] * 5,
        )
        cls.player.program.collection.add(cls.public)
        cls.foreign.program.collection.add(cls.public)

    def setUp(self):
        self.client.force_login(self.user)
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=10))
        self.enterContext(patch("dashboard.state.dashboard_version", return_value=11))
        self.receiver, self.key = Receiver.provision(player=self.player, name="Desk")
        _, self.other_key = Receiver.provision(player=self.foreign, name="Window")

    def url(self, route, *args, player=None):
        return reverse("dashboard:" + route, args=[(player or self.player).pk, *args])

    def upload(self, **data):
        response = self.client.post(self.url("library-create"), {
            "expected": json.dumps(_expected(self.player)), "title": "Tide",
            "file": tone_upload(), "trim_start": "0.25", "trim_end": "2.75",
            "loop_crossfade": "0.5", "loudness": "-24", "loudness_target": "-20",
            **data,
        })
        self.player.refresh_from_db()
        return response

    def make(self, **data):
        response = self.upload(**data)
        self.assertEqual(response.status_code, 201, response.content[:250])
        self.assertContains(self.client.get(response.json()["card_url"]), "Tide")
        return Sound.objects.get(pk=response.json()["sound_id"])

    def command(self, route, player=None, **data):
        player = player or self.player
        response = self.client.post(
            self.url(route, player=player), {"expected": _expected(player), **data}, content_type="application/json",
        )
        player.refresh_from_db()
        return response

    def api(self, route, key):
        response = self.client.get("/api/" + route, HTTP_X_API_KEY=key)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_manager_edits_words_and_artwork_of_sounds_they_created(self):
        sound = self.make()
        rows = {row["sound_id"]: row for row in build_player_state(self.player)["mix"]}
        self.assertEqual(
            (rows[sound.pk]["editable"], rows[sound.pk]["artist_editable"], rows[sound.pk]["tag_list"]), (True, True, []),
        )
        edit_url = self.url("library-edit", sound.pk)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(edit_url, {
                "title": "Low tide", "artist": "Harbour", "flavor": "Slack water.",
                "tags": "Sea\nsea\nTide", "art": png_upload(),
            })
        self.assertEqual(response.status_code, 200, response.content[:250])
        sound.refresh_from_db()
        self.assertEqual((sound.title, sound.artist_legacy, sound.flavor), ("Low tide", "Harbour", "Slack water."))
        self.assertCountEqual(sound.tags.names(), ["Sea", "Tide"])
        self.assertCountEqual(response.json()["sound"]["tag_list"], ["Sea", "Tide"])
        first_art = sound.art.name
        self.assertTrue(first_art)

        # New artwork replaces the old file once the row commits.
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(edit_url, {"title": "Low tide", "art": png_upload()}).status_code, 200)
        sound.refresh_from_db()
        self.assertNotEqual(sound.art.name, first_art)
        self.assertFalse(sound.art.storage.exists(first_art))
        self.assertEqual(sound.artist_legacy, "The venue")

        # The manager's own artist upload is editable, but not its artist credit.
        own = Sound.objects.create(
            title="Mine", file="sounds/mine.flac", embeddings=[0] * 5, published=True, created_by=self.user,
            artist=Artist.objects.create(user=self.user, name="Maker"),
        )
        self.assertEqual(self.client.post(self.url("library-edit", own.pk), {"title": "Mine too", "artist": "Else"}).status_code, 200)
        own.refresh_from_db()
        self.assertEqual((own.title, own.artist_name), ("Mine too", "Maker"))

        # Sounds without a creator, or made by another account, stay as they are.
        theirs = Sound.objects.create(title="Theirs", file="sounds/theirs.flac", embeddings=[0] * 5, created_by=self.other)
        for target in (self.public, theirs):
            self.assertEqual(self.client.post(self.url("library-edit", target.pk), {"title": "Mine"}).status_code, 404)
        self.player.program.collection.add(self.public)
        self.assertFalse(edit_info_for(self.player, self.public)["editable"])
        self.assertEqual(self.client.post(edit_url, {"title": ""}).status_code, 400)
        self.assertEqual(self.client.get(edit_url).status_code, 405)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(edit_url, {"title": "Taken"}).status_code, 404)
        self.assertEqual(self.client.post(self.url("library-edit", sound.pk, player=self.foreign), {"title": "Taken"}).status_code, 404)
        sound.refresh_from_db()
        self.assertEqual(sound.title, "Low tide")

    def test_create_trim_check_load_remove_and_keep(self):
        self.assertFalse(Artist.objects.exists())
        sound = self.make()
        self.assertEqual(sound.private_player, self.player)
        self.assertEqual(sound.created_by, self.player.manager.user)
        self.assertFalse(sound.published or sound.artist_id or sound.art)
        self.assertEqual(sound.artist_name, self.player.manager.name)
        self.assertEqual((sound.trim_start, sound.trim_end, sound.loop_crossfade), (.25, 2.75, .5))
        self.assertEqual((sound.duration, sound.loudness_gain_db, sound.loudness_lufs), (2, 4, -20))
        audio, rate = stored_audio(sound)
        self.assertEqual(len(audio), rate * 2)
        self.assertEqual(self.player.control_mode, "operator")
        self.assertEqual([row.sound_id for row in self.player.playing.layers], [sound.pk])
        self.assertCountEqual(self.player.library(), [sound, self.public])
        self.assertFalse(self.player.program.collection.filter(pk=sound.pk).exists())
        self.assertEqual(self.api("player", self.key)["layers"][0]["title"], sound.title)
        self.assertEqual(self.api("cosound", self.key), {str(sound.pk): 1})
        link = self.api("manifest", self.key)[str(sound.pk)]
        response = Client().get(urlsplit(link).path)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(b"".join(response.streaming_content).startswith(b"fLaC"))
        with patch("django.core.signing.time.time", return_value=9999999999):
            self.assertEqual(Client().get(urlsplit(link).path).status_code, 404)
        self.receiver.revoke()
        self.assertEqual(Client().get(urlsplit(link).path).status_code, 404)
        saved = self.command("save-mix", title="Morning").json()["saved_mix"]
        self.assertContains(self.client.get(self.url("library")), "Morning")
        self.assertEqual(self.command("remove", sound_id=sound.pk).status_code, 200)
        self.assertFalse(self.player.playing)
        self.assertIn(sound, eligible_sounds(self.player))
        self.assertEqual(self.command("load-mix", mix_id=saved["id"]).status_code, 200)
        self.assertEqual(self.player.playing.layers[0].sound_id, sound.pk)
        self.assertFalse(Artist.objects.exists())

    def test_operator_and_receiver_isolation_even_for_invalid_program_links_and_json(self):
        sound = self.make(art=png_upload())
        Sound.objects.filter(pk=sound.pk).update(published=True)
        self.foreign.program.collection.add(sound)
        self.foreign.update(self.player.playing)
        SpatialRoom.objects.create(player=self.foreign, enabled=True)
        for kind in ("audio", "art"):
            response = self.client.get(self.url("library-media", sound.pk, kind))
            self.assertIn("no-store", response["Cache-Control"])
            self.assertTrue(b"".join(response.streaming_content))
        page = self.client.get(self.url("library"))
        self.assertContains(page, "Tide")
        self.assertNotContains(page, sound.file.name)
        self.assertNotContains(page, sound.art.name)
        state = self.client.get(self.url("state")).json()
        self.assertEqual(state["mix"][0]["artwork_url"], self.url("library-media", sound.pk, "art"))
        with patch("core.player_events.publish_player_changes") as changed:
            publish_current_mix(self.player.pk, "default")
            changed.assert_called_once_with([self.player.pk])
        self.client.force_login(self.other)
        self.assertEqual(self.upload().status_code, 404)
        self.assertEqual(self.client.get(self.url("library")).status_code, 404)
        self.assertEqual(self.foreign.library(), [self.public])
        for route in ("library", "playing", "state", "system-layout"):
            response = self.client.get(self.url(route, player=self.foreign))
            self.assertNotContains(response, sound.title)
            self.assertNotContains(response, sound.art.name)
        with patch("dashboard.views_library.private_storage_url") as sign:
            for player in (self.player, self.foreign):
                for args in (("library-sound", sound.pk), ("library-media", sound.pk, "audio"),
                             ("library-media", sound.pk, "art")):
                    self.assertEqual(self.client.get(self.url(*args, player=player)).status_code, 404)
            sign.assert_not_called()
        self.foreign.update(Prediction.new())
        self.assertEqual(self.command("add", player=self.foreign, sound_id=sound.pk).status_code, 400)
        for key in (self.player.token, self.other_key):
            with patch("app.api.private_storage_url") as sign:
                self.assertEqual(set(self.api("manifest", key)), {str(self.public.pk)})
                sign.assert_not_called()
            self.assertEqual(self.api("cosound", key), {})
            response = self.api("player", key)
            self.assertEqual(response["layers"], [])
            self.assertEqual(response["spatial_room"]["tracks"], [])
            self.assertEqual(response["playback_sync"]["previous_layers"], [])

    def test_rejects_bad_audio_artwork_and_oversized_crop_without_changing_audio(self):
        first = self.make()
        before = self.player.playback_sync
        for data in (
            {"file": SimpleUploadedFile("waves.wav", b"broken")},
            {"art": SimpleUploadedFile("cover.png", b"broken")},
            {"trim_end": "0.1"},
        ):
            self.assertEqual(self.upload(**data).status_code, 400)
        with override_settings(SOUND_MAX_SECONDS=1):
            self.assertContains(self.upload(), "Trim", status_code=400)
        with patch.object(InMemoryStorage, "_save", side_effect=OSError):
            self.assertContains(self.upload(), "retry", status_code=503)
        self.assertEqual(list(self.player.private_sounds.all()), [first])
        self.assertEqual(self.player.playback_sync, before)
        with override_settings(SOUND_MAX_SECONDS=1):
            self.assertEqual(self.make(trim_end=1.25, action="save").duration, .5)
        self.assertEqual(self.player.playback_sync, before)

    def test_concurrent_change_during_bake_discards_uploaded_objects(self):
        written = []
        save = InMemoryStorage._save

        def concurrent(storage, name, content):
            Player.objects.filter(pk=self.player.pk).update(control_mode="operator")
            written.append(name)
            return save(storage, name, content)

        with patch.object(InMemoryStorage, "_save", concurrent):
            self.assertEqual(self.upload(art=png_upload()).status_code, 409)
        self.assertFalse(self.player.private_sounds.exists())
        self.assertFalse(self.player.playing)
        self.assertEqual(len(written), 2)
        for name in written:
            self.assertFalse(default_storage.exists(name))

    def test_private_and_artist_uploads_never_reuse_keys(self):
        self.make(art=png_upload(), action="save")
        self.make(art=png_upload(), action="save")
        Artist.objects.create(user=self.user, name="Creator")
        for _ in range(2):
            response = self.client.post(reverse("library:create_sound"), {
                "title": "Tide", "file": tone_upload(), "art": png_upload(),
            })
            self.assertEqual(response.status_code, 201)
        sounds = Sound.objects.exclude(pk=self.public.pk)
        self.assertEqual(len({s.file.name for s in sounds}), 4)
        self.assertEqual(len({s.art.name for s in sounds}), 4)
        for sound in sounds:
            self.assertRegex(sound.file.name, r"^sounds/[0-9a-f]{32}\.flac$")
            self.assertRegex(sound.art.name, r"^sound_arts/[0-9a-f]{32}\.png$")
        self.assertEqual(Sound.objects.get(pk=self.public.pk).file.name, "sounds/rain.flac")

    def test_permissions_flag_csrf_and_discussion(self):
        url = self.url("library-create")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(url).status_code, 403)
        self.assertEqual(self.client.get(url).status_code, 405)
        Comment.objects.create(user=self.user, post=self.player.program.post, body="Wonderful")
        response = self.client.get(self.url("library"), HTTP_HX_REQUEST="true")
        for words in ("In the hall", "Wonderful", "Loop crossfade", "Loudness target", "Create &amp; add"):
            self.assertContains(response, words)
        self.assertNotContains(response, "hx-post")
        sound = self.make()
        with override_settings(OPERATOR_DASHBOARD_ENABLED=False):
            self.assertEqual(self.upload().status_code, 404)
            self.assertNotIn(str(sound.pk), self.api("manifest", self.key))
            self.assertEqual(self.client.get(self.url("library-media", sound.pk, "audio")).status_code, 404)
        self.client.logout()
        self.assertEqual(self.upload().status_code, 404)
        self.assertEqual(self.client.get(self.url("library-sound", sound.pk)).status_code, 404)

    def test_private_sounds_are_operator_only_in_both_awaken_policies(self):
        listener = Listener.objects.create(user=self.user)
        sound = self.make()
        Sound.objects.filter(pk=sound.pk).update(published=True)
        self.player.program.collection.add(sound)
        self.player.program.collection.remove(self.public)
        listener.collection.add(sound)
        for policy in (random_predictor, stable_preference_predictor):
            with self.subTest(policy=policy.name), override_settings(COSOUND_CORE_PREDICTOR=policy.module_path):
                self.assertEqual(Algorithm.awaken(self.player, listener), self.player.playing)
                self.command("return-to-algorithm")
                self.assertIsNone(Algorithm.awaken(self.player, listener))
                self.assertFalse(self.player.playing)
                self.assertEqual(self.command("add", sound_id=sound.pk).status_code, 200)

    def test_admin_filters_cannot_list_select_publish_or_import_private_sounds(self):
        sound = self.make()
        request = RequestFactory().get("/")
        request.user = self.other
        self.assertNotIn(sound, admin.site._registry[Sound].get_queryset(request))
        resource = SoundResource()
        self.assertNotIn(sound, resource.get_queryset())
        with self.assertRaises(IntegrityError), transaction.atomic():
            resource.do_instance_save(Sound(pk=sound.pk, title="Collision"), is_create=True)
        with self.assertRaises(ValidationError):
            resource.do_instance_save(Sound(file=sound.file.name), is_create=True)
        sound.refresh_from_db()
        self.assertEqual(sound.private_player_id, self.player.pk)
        form = PlayerProgramForm(instance=self.player.program)
        for field in (form.fields["baseline"], form.fields["collection"], ProgramTrackReverbForm().fields["sound"]):
            self.assertNotIn(sound, field.queryset)
        self.client.force_login(self.other)
        url = reverse("admin:core_player_room_layout", args=[self.player.pk])
        self.assertEqual(self.client.get(url).json()["tracks"], [])
        body = {"revision": 0, "enabled": True, "speakers": [], "tracks": []}
        response = self.client.post(url, body, content_type="application/json")
        self.assertEqual(response.json()["tracks"], [])

    def test_private_signatures_are_short_and_never_cached(self):
        storage = Mock(spec=S3Storage, querystring_auth=True, custom_domain=None)
        file = SimpleNamespace(storage=storage, name="sounds/private.flac")
        storage.url.side_effect = ["first", "next"]
        self.assertEqual(private_storage_url(file), "first")
        self.assertEqual(private_storage_url(file), "next")
        storage.url.assert_called_with(
            file.name, expire=300, parameters={"ResponseCacheControl": "private, no-store"},
        )
