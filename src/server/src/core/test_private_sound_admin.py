import tempfile
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.eligibility import eligible_sounds
from core.models import Manager, Player, Sound, User, Cosound, Listener
from library.models import SoundMix
from library.utils import serialize_sounds
from app.utils import serialize_mix
from media_search.models import MediaImport


class PrivateSoundAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(username="owner", email="owner@example.com", password="pw")
        cls.moderator = User.objects.create_user(username="moderator", is_staff=True, password="pw")
        cls.moderator.user_permissions.add(*Permission.objects.filter(content_type__app_label="core", codename__in=["view_sound","change_sound","add_sound"]))
        manager = Manager.objects.create(user=cls.superuser, name="Venue manager")
        cls.player = Player.objects.create(manager=manager, name="Kipnes")
        cls.other_player = Player.objects.create(manager=manager, name="Office")
        cls.other_sound = Sound.objects.create(
            title="Office only", private_player=cls.other_player, file="sounds/office.wav",
            embeddings=[0, 0, 0, 0, 0],
        )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings_override = override_settings(MEDIA_ROOT=self.tmp.name, MEDIA_URL="/media/")
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.source = Sound(
            title="Ocean", private_player=self.player, created_by=self.superuser,
            artist_legacy="Creator", embeddings=[0, 0, 0, 0, 0],
            flavor="Ocean waves", duration=23.7, seamless=True,
        )
        self.source.file.save("ocean.wav", ContentFile(b"audio-bytes"), save=False)
        self.source.art.save("ocean.png", ContentFile(b"art-bytes"), save=False)
        self.source.save()
        self.source.tags.add("water")
        MediaImport.objects.create(
            sound=self.source, provider="freesound", provider_id="123", creator="Original author",
            license="by", license_url="https://creativecommons.org/licenses/by/4.0/",
            source_url="https://freesound.org/s/123/", attribution="Original author (CC BY)",
        )
        self.client.force_login(self.superuser)
        self.list_url = reverse("admin:core_sound_private_list")
        self.review_url = reverse("admin:core_sound_private_review", args=[self.source.pk])

    def review(self):
        return self.client.get(self.review_url).context["review"]

    def test_superuser_inventory_is_separate_and_room_filter_works(self):
        response = self.client.get(self.list_url)
        self.assertContains(response, "Ocean")
        self.assertContains(response, "Kipnes")
        self.assertContains(response, "Office only")
        self.assertContains(response, "Player only")
        self.assertContains(self.client.get(self.list_url, {"room": self.player.pk}), "Ocean")
        self.assertNotContains(self.client.get(self.list_url, {"room": self.player.pk}), "Office only")
        self.assertNotContains(self.client.get(reverse("admin:core_sound_changelist")), "Ocean")
        self.assertContains(self.client.get(reverse("admin:core_sound_changelist")), "Player-only sounds")
        self.assertNotContains(self.client.get(self.list_url, {"q": "Office"}), "Ocean")
        self.assertFalse(Sound.objects.published().filter(pk=self.source.pk).exists())

    def test_regular_sound_staff_cannot_view_preview_or_publish(self):
        self.client.force_login(self.moderator)
        media = reverse("admin:core_sound_private_media", args=[self.source.pk, "audio"])
        self.assertEqual(self.client.get(self.list_url).status_code, 403)
        self.assertEqual(self.client.get(self.review_url).status_code, 403)
        self.assertEqual(self.client.get(media).status_code, 403)
        self.assertEqual(self.client.post(self.review_url, {"confirm_rights": "on"}).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:core_sound_change", args=[self.source.pk])).status_code, 302)

    def test_confirmation_and_csrf_required_and_preview_private(self):
        response = self.client.get(self.review_url)
        self.assertContains(response, "Publish a public copy")
        self.assertContains(response, "Original author")
        media = reverse("admin:core_sound_private_media", args=[self.source.pk, "audio"])
        audio = self.client.get(media)
        self.assertEqual(b"".join(audio.streaming_content), b"audio-bytes")
        self.assertIn("no-cache", audio["Cache-Control"])
        self.assertEqual(self.client.post(self.review_url, {"review": self.review()}).status_code, 400)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.superuser)
        self.assertEqual(csrf.post(self.review_url, {"review": self.review(), "confirm_rights": "on"}).status_code, 403)
        self.assertFalse(Sound.objects.published().exists())

    def test_publish_copies_media_and_metadata_without_exposing_original_or_mixes(self):
        mix = Cosound.get_or_create_from_layers([(self.source.pk, 1)])
        saved = SoundMix.objects.create(creator=self.superuser, cosound=mix, title="Private room mix")
        listener = Listener.objects.create(user=self.superuser)
        token = self.review()
        response = self.client.post(self.review_url, {"review": token, "confirm_rights": "on"})
        self.assertEqual(response.status_code, 302)
        self.source.refresh_from_db()
        public = self.source.public_copy
        self.assertIsNotNone(public)
        self.assertNotEqual(public.pk, self.source.pk)
        self.assertTrue(public.published)
        self.assertIsNone(public.private_player_id)
        self.assertFalse(self.source.published)
        self.assertEqual(self.source.private_player_id, self.player.pk)
        self.assertIn(self.source, eligible_sounds(self.player))
        self.assertNotIn(self.source, eligible_sounds(self.other_player))
        self.assertNotEqual(public.file.name, self.source.file.name)
        self.assertNotEqual(public.art.name, self.source.art.name)
        with public.file.open("rb") as stream:
            self.assertEqual(stream.read(), b"audio-bytes")
        with public.art.open("rb") as stream:
            self.assertEqual(stream.read(), b"art-bytes")
        self.assertEqual(public.duration, self.source.duration)
        self.assertEqual(list(public.tags.names()), ["water"])
        self.assertEqual(public.asLayer()["credits"][0]["creator"], "Original author")
        self.assertEqual(public.media_imports.get().provider_id, "123")
        self.assertEqual(list(Sound.objects.published()), [public])
        serialized = serialize_sounds(Sound.objects.published())
        self.assertEqual([item["sound_id"] for item in serialized], [public.pk])
        self.assertEqual(serialized[0]["credits"][0]["creator"], "Original author")
        self.assertEqual(list(mix.layers.all()), [self.source])
        self.assertEqual(serialize_mix(saved)["layers"], [])
        self.assertNotIn(saved, SoundMix.collect(listener))
        public_search = Client().get(reverse("library:search"), {"q": "Ocean"}, HTTP_HX_REQUEST="true")
        self.assertContains(public_search, "Ocean")
        self.assertNotContains(public_search, self.source.file.name)
        self.assertEqual(self.client.post(self.review_url, {"review": token, "confirm_rights": "on"}).status_code, 302)
        self.assertEqual(Sound.objects.published().count(), 1)
        self.assertContains(self.client.get(self.list_url), "Published")
        self.assertEqual(self.player.program.collection.count(), 0)

    def test_stale_or_failed_publication_leaves_original_unchanged(self):
        old = self.review()
        self.source.title = "Updated Ocean"
        self.source.save(update_fields=["title", "updated_at"])
        response = self.client.post(self.review_url, {"review": old, "confirm_rights": "on"})
        self.assertContains(response, "changed since you reviewed", status_code=400)
        current = self.review()
        with patch("core.private_sound_admin.MediaImport.objects.bulk_create", side_effect=RuntimeError("test failure")):
            response = self.client.post(self.review_url, {"review": current, "confirm_rights": "on"})
        self.assertContains(response, "Publication failed", status_code=400)
        self.source.refresh_from_db()
        self.assertIsNone(self.source.public_copy_id)
        self.assertFalse(Sound.objects.published().exists())
        self.assertTrue(self.source.file.storage.exists(self.source.file.name))
        self.assertTrue(self.source.art.storage.exists(self.source.art.name))
        self.assertEqual(len(self.source.file.storage.listdir("sounds")[1]), 1)
        self.assertEqual(len(self.source.art.storage.listdir("sound_arts")[1]), 1)

    @override_settings(FREESOUND_ALLOW_NONCOMMERCIAL=False)
    def test_disallowed_licence_blocks_publication(self):
        self.source.media_imports.update(license="by-nc")
        response = self.client.post(self.review_url, {"review": self.review(), "confirm_rights": "on"})
        self.assertContains(response, "no longer allowed", status_code=400)
        self.assertFalse(Sound.objects.published().exists())
