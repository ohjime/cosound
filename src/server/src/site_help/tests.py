from django.test import SimpleTestCase
from django.urls import reverse


class HelpPageTests(SimpleTestCase):
    def test_help_is_a_standalone_public_page(self):
        response = self.client.get(reverse("site_help:index"))
        self.assertContains(response, "This is the help page.")
        self.assertContains(response, f'href="{reverse("app:home_page")}"')
        self.assertNotContains(response, 'id="vote-header"')
