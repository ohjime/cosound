"""A player-only sound stays private even if published or linked elsewhere."""

import json
from unittest.mock import patch

from django.contrib import admin
from django.core.files.storage import InMemoryStorage
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app.utils import serialize_mix
from app.views import _library_context
from core.models import Artist, Cosound, Listener, Manager, Player, Post, Prediction, Sound, User
from explore.models import PublicPost
from explore.renderer import get_published_posts
from library.models import SoundMix
from library.utils import collected_sounds, get_random_sounds, picker_tag_facets, serialize_sounds
from vote.models import Vote
from vote.utils import serialize_player_for_carousel
from vote.views import submit_vote


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class PrivateSoundVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="manager", email="manager@example.com")
        manager = Manager.objects.create(user=cls.user, name="Manager")
        cls.listener = Listener.objects.create(user=cls.user)
        cls.player = Player.objects.create(manager=manager, name="Venue", control_mode="operator")
        cls.private = Sound.objects.create(
            title="Secret bells", file="sounds/secret.flac", art="sound_arts/secret.jpg",
            private_player=cls.player, artist=Artist.objects.create(user=cls.user, name="Artist"),
            published=True, embeddings=[0] * 5,
        )
        cls.public = Sound.objects.create(
            title="Public bells", file="sounds/public.flac", published=True, embeddings=[0] * 5,
        )
        cls.private.tags.add("Chimes", "SecretTag")
        cls.public.tags.add("Chimes")
        cls.listener.collection.add(cls.private, cls.public)
        cls.mix = Cosound.get_or_create_from_layers([(cls.private.pk, 1), (cls.public.pk, 1)])
        cls.saved = SoundMix.objects.create(creator=cls.user, cosound=cls.mix, title="Secret mix")
        cls.visible_mix = Cosound.get_or_create_from_layers([(cls.public.pk, 1)])
        cls.visible = SoundMix.objects.create(creator=cls.user, cosound=cls.visible_mix, title="Public mix")

    def setUp(self):
        self.client.force_login(self.user)

        # Fail even if an unauthorized URL is resolved and later discarded.
        url = InMemoryStorage.url

        def check_url(storage, name):
            self.assertNotIn(name, {self.private.file.name, self.private.art.name})
            return url(storage, name)

        self.enterContext(patch.object(InMemoryStorage, "url", check_url))

    def test_private_sounds_never_enter_public_or_artist_collections(self):
        for user in (None, self.user):
            with self.subTest(user=user):
                self.assertEqual(list(Sound.objects.visible_to(user)), [self.public])
                self.assertEqual([s["sound_id"] for s in get_random_sounds(user)], [self.public.pk])
                self.assertEqual(serialize_sounds([self.private], user), [])
                facets = picker_tag_facets(user)
                self.assertEqual([(t["name"], t["count"]) for t in facets], [("Chimes", 1)])
        self.assertEqual(list(collected_sounds(self.user)), [self.public])
        self.assertEqual(_library_context(self.user)["liked_sound_count"], 1)
        for route, params in (
            ("library:liked_list", {}),
            ("library:search", {"q": "bells"}),
            ("library:search", {"tag": "Chimes"}),
            ("card_demo:index", {}),
        ):
            response = self.client.get(reverse(route), params, HTTP_HX_REQUEST="true")
            self.assertContains(response, "Public bells")
            self.assertNotContains(response, "Secret")
        suggestions = self.client.get(reverse("library:tag_search"), {"q": "Sec"}, HTTP_HX_REQUEST="true")
        self.assertNotContains(suggestions, "SecretTag")

    def test_saved_mixes_are_scoped_and_cannot_be_overwritten_from_the_public_library(self):
        self.assertEqual([s["sound_id"] for s in serialize_mix(self.saved)["layers"]], [self.public.pk])
        self.assertEqual(SoundMix.collect(self.listener), [self.visible])
        self.assertEqual(_library_context(self.user)["saved_mix_count"], 1)
        response = self.client.get(reverse("library:saved_list"), HTTP_HX_REQUEST="true")
        self.assertContains(response, "Public mix")
        self.assertNotContains(response, "Secret")
        for route, data, status in (
            (reverse("library:keep_sound"), {"sound_id": self.private.pk}, 404),
            (reverse("library:delete_mix", args=[self.saved.pk]), {}, 404),
            (reverse("library:save_confirm"), {
                "layers": json.dumps([{"sound_id": self.private.pk, "sound_gain": 1}]),
            }, 400),
            (reverse("library:save_confirm"), {
                "layers": json.dumps([{"sound_id": self.public.pk, "sound_gain": 1}]),
                "title": self.saved.title, "overwrite": "1",
            }, 200),
        ):
            self.assertEqual(self.client.post(route, data, HTTP_HX_REQUEST="true").status_code, status)
        self.assertTrue(SoundMix.objects.filter(pk=self.saved.pk, cosound=self.mix).exists())

    def test_explore_feed_detail_and_discussion_exclude_a_fixed_mix_with_private_layers(self):
        visible = PublicPost.objects.create(post=self.player.program.post, cosound=self.visible_mix)
        hidden = PublicPost.objects.create(
            post=Post.objects.create(title="Secret post", composer=self.user, publication_date=timezone.now()),
            cosound=self.mix,
        )
        self.assertEqual(list(get_published_posts()), [visible])
        self.assertEqual([s["sound_id"] for s in hidden.cosound_sounds()], [self.public.pk])
        for route in ("explore:index", "app:home_initial"):
            response = self.client.get(reverse(route), HTTP_HX_REQUEST="true")
            self.assertContains(response, "Public bells")
            self.assertNotContains(response, "Secret")
        for route in ("explore:detail", "explore:discussion"):
            self.assertEqual(self.client.get(reverse(route, args=[hidden.slug])).status_code, 404)

    def test_admin_mix_lists_and_choices_exclude_private_layers(self):
        PublicPost.objects.create(post=self.player.program.post, cosound=self.mix)
        Vote.objects.create(player=self.player, voter=self.listener, cosound=self.mix, pleasant=1)
        request = RequestFactory().get("/")
        request.user = self.user
        for model in (PublicPost, SoundMix, Vote):
            model_admin = admin.site._registry[model]
            queryset = model_admin.get_queryset(request)
            self.assertFalse(queryset.filter(cosound=self.mix).exists())
            field = model_admin.formfield_for_foreignkey(model._meta.get_field("cosound"), request)
            self.assertEqual(list(field.queryset), [self.visible_mix])

    def test_voting_still_works_for_a_room_with_no_public_layers(self):
        playing = Prediction.new()
        playing.add_layer(self.private.pk)
        self.player.update(playing)
        labels = serialize_player_for_carousel(self.player, self.user)
        self.assertEqual(labels, [{
            "kind": "layer", "sound_id": self.private.pk, "sound_gain": 1.0,
            "sound_title": self.private.title, "sound_artist": "", "artist_url": "",
            "artwork_url": "", "gain": 100, "flavor": "", "tags": "Room sound", "saved": False,
        }])
        request = RequestFactory().post("/", {"pleasant": "1"})
        request.GET = {"player": self.player.token}
        request.user = self.user
        request.htmx = True
        self.assertIn("vote-success", submit_vote(request)["HX-Trigger"])
        self.assertEqual(list(Vote.objects.get().cosound.layers.all()), [self.private])
        self.player.program.collection.add(self.public)
        playing.add_layer(self.public.pk)
        self.player.update(playing)
        request.POST = {"activation": "1"}
        result = json.loads(submit_vote(request)["HX-Trigger"])
        self.assertEqual([s["sound_id"] for s in result["player-activated"]["layers"]], [self.private.pk, self.public.pk])
        self.player.refresh_from_db()
        self.assertEqual(self.player.playing, playing)
