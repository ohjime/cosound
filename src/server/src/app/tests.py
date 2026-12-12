from django.test import TestCase
from django.urls import reverse

from core.models import Cosound, Listener, Sound, User
from library.models import SoundMix


class AppNavigationTabsTests(TestCase):
    def test_home_page_renders_explore_center_and_library_right(self):
        response = self.client.get(reverse("app:home_initial"), HTTP_HX_REQUEST="true")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-label="EXPLORE"')
        self.assertContains(response, reverse("explore:index"))
        self.assertContains(response, 'aria-label="LIBRARY"')
        self.assertContains(response, reverse("app:home_tab_library"))
        content = response.content.decode()
        self.assertLess(
            content.index('aria-label="EXPLORE"'),
            content.index('aria-label="LIBRARY"'),
        )

    def test_home_library_link_opens_library_without_loading_explore_first(self):
        home = self.client.get(reverse("app:home_page"), {"tab": "library"})
        initial_url = reverse("app:home_initial")
        self.assertContains(home, f'hx-get="{initial_url}?tab=library"')
        self.assertContains(home, 'id="page-loader"')

        library = self.client.get(initial_url, {"tab": "library"}, HTTP_HX_REQUEST="true")
        self.assertContains(library, 'id="core-header"')
        self.assertContains(library, 'id="home-library-create"')
        self.assertNotContains(library, 'id="vote-header"')
        self.assertRegex(library.content.decode(), r'id="home-tab-library"[^>]+\bchecked\b')
        self.assertNotRegex(library.content.decode(), r'id="home-tab-explore"[^>]+\bchecked\b')

    def test_home_about_link_opens_the_about_tab_directly(self):
        home = self.client.get(reverse("app:home_page"), {"tab": "about"})
        initial_url = reverse("app:home_initial")
        self.assertContains(home, f'hx-get="{initial_url}?tab=about"')

        about = self.client.get(initial_url, {"tab": "about"}, HTTP_HX_REQUEST="true")
        self.assertContains(about, 'id="core-header"')
        self.assertRegex(about.content.decode(), r'id="home-tab-about"[^>]+\bchecked\b')
        self.assertNotRegex(about.content.decode(), r'id="home-tab-explore"[^>]+\bchecked\b')
        self.assertNotContains(about, 'id="home-library-create"')

    def test_about_uses_a_fade_instead_of_scaling_its_full_height(self):
        initial_url = reverse("app:home_initial")
        explore = self.client.get(initial_url, HTTP_HX_REQUEST="true")
        about = self.client.get(initial_url, {"tab": "about"}, HTTP_HX_REQUEST="true")

        self.assertContains(explore, 'data-home-intro="motion-safe:motion-delay-200 motion-safe:motion-preset-expand"')
        self.assertContains(about, 'data-home-intro="motion-safe:motion-delay-200 motion-safe:motion-preset-fade"')
        self.assertContains(about, 'data-home-stage="about"')

    def test_navigation_marks_all_tabs_for_scoped_loading_feedback(self):
        response = self.client.get(reverse("app:home_initial"), HTTP_HX_REQUEST="true")

        self.assertNotContains(response, "data-swap-height")
        self.assertContains(response, 'hx-swap="innerHTML"', count=3)
        self.assertContains(response, 'hx-target="#tab_content"', count=3)
        self.assertContains(response, 'hx-sync="#tab_content:replace"', count=3)
        self.assertContains(response, 'aria-controls="tab_content"', count=3)
        self.assertContains(response, 'data-home-tab-marker', count=1)
        self.assertContains(response, 'data-home-tab-status', count=1)


class AppTabBodyTests(TestCase):
    def test_library_stats_use_the_listener_and_saved_mix_counts(self):
        user = User.objects.create_user(
            username="stats-listener",
            email="stats-listener@example.com",
            password="password",
        )
        sounds = [
            Sound.objects.create(
                published=True,
                file=f"sounds/stats-{index}.wav",
                title=f"Stats sound {index}",
                embeddings=[0, 0, 0, 0, 0],
            )
            for index in range(2)
        ]
        listener = Listener.objects.create(user=user)
        listener.collection.add(*sounds)
        self.client.force_login(user)

        for index in range(3):
            cosound = Cosound.objects.create(
                hashset=f"stats-hashset-{index}",
                hashid=f"stats-hashid-{index}",
            )
            SoundMix.objects.create(creator=user, cosound=cosound)

        response = self.client.get(
            reverse("app:home_tab_library"), HTTP_HX_REQUEST="true"
        )

        self.assertContains(response, ">2</div>")
        self.assertContains(response, ">3</div>")
        self.assertContains(
            response, f'hx-get="{reverse("library:liked_list")}"'
        )
        self.assertContains(
            response, f'hx-get="{reverse("library:saved_list")}"'
        )

    def test_library_tab_renders_one_content_region(self):
        response = self.client.get(
            reverse("app:home_tab_library"), HTTP_HX_REQUEST="true"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-core-tab-body")
        self.assertNotContains(response, "data-tab-primary")
        self.assertNotContains(response, "data-tab-secondary")
        self.assertContains(response, "data-cosound-mixer-root")
        self.assertContains(response, "data-library-artwork-placeholder")
        self.assertContains(response, '"is_draft": true')
        self.assertNotContains(response, "Click anywhere to start")
        self.assertNotContains(response, "Your Mixes")

    def test_about_tab_renders_one_continuous_article(self):
        response = self.client.get(
            reverse("app:home_tab_about"), HTTP_HX_REQUEST="true"
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "data-core-tab-body")
        self.assertNotContains(response, "data-tab-primary")
        self.assertNotContains(response, "data-tab-secondary")
        self.assertContains(response, "Sound, chosen by the room")
        self.assertContains(response, "Two sensors, two different signals")
        self.assertNotContains(response, "Read In-Depth Technical Details ↓")
        content = response.content.decode()
        self.assertLess(
            content.index("Sound, chosen by the room"),
            content.index("Two sensors, two different signals"),
        )


class AppLibraryCreateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from core.models import Artist

        cls.artist_user = User.objects.create_user(
            username="tab-artist", email="tab-artist@example.com", password="pw"
        )
        Artist.objects.create(user=cls.artist_user, name="Tab Artist")
        cls.listener_user = User.objects.create_user(
            username="tab-listener", email="tab-listener@example.com", password="pw"
        )

    def library(self):
        return self.client.get(reverse("app:home_tab_library"), HTTP_HX_REQUEST="true")

    def test_there_is_no_separate_studio_tab(self):
        self.client.force_login(self.artist_user)
        response = self.client.get(reverse("app:home_initial"), HTTP_HX_REQUEST="true")
        self.assertNotContains(response, 'aria-label="STUDIO"')

    def test_library_does_not_allow_create_when_signed_out(self):
        response = self.library()
        self.assertContains(response, "allowCreate: false")
        self.assertContains(response, "artistName: ''")
        # The placeholder login swaps Create over.
        self.assertContains(response, 'id="home-library-create"')

    def test_library_does_not_allow_create_for_a_listener_without_an_artist(self):
        self.client.force_login(self.listener_user)
        self.assertContains(self.library(), "allowCreate: false")

    def test_library_allows_create_for_an_artist(self):
        self.client.force_login(self.artist_user)
        response = self.library()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-cosound-mixer-root")
        self.assertContains(response, "allowCreate: true")
        self.assertContains(response, "artistName: 'Tab Artist'")
        self.assertContains(response, '"is_draft": true')
        self.assertContains(response, "Create a new sound")
        self.assertContains(response, "Use a sound from your library")
        self.assertContains(response, "Type a story for this sound")
        # Create swaps the card like a library pick does.
        self.assertContains(response, 'hx-get="/library/carousel/"')
        # What comes back is a new sound's face, carrying the uploads.
        self.assertContains(response, 'accept="audio/*"')
        self.assertContains(response, "Upload sound")
        self.assertContains(response, 'accept="image/*"')
        self.assertContains(response, "Upload artwork")
        # It is still the library: the collection stats stay.
        self.assertContains(response, "Favourited Sounds")
