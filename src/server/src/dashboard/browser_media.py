"""Opt-in loopback Chromium coverage for the operator's two media sources."""

from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from playwright.async_api import expect

from core.models import Sound
from library.test_new_sounds import png_upload, tone_upload
from media_search.providers import ProviderError
from media_search.test_views import ART_ID, metadata, original

from .browser_playing import DashboardBrowserCase


@override_settings(FREESOUND_ENABLED=True, OPENVERSE_ENABLED=True)
class MediaPickerBrowserTests(DashboardBrowserCase):
    async def test_create_from_playing(self):
        audio = "https://preview.example.org/rain.wav"
        image = "https://preview.example.org/cloud.png"

        def results(provider, query, **options):
            if query == "offline":
                raise ProviderError("Search is unavailable today.")
            sound = provider == "freesound"
            identifier = "42" if sound else ART_ID
            return [{
                **metadata(provider, identifier), "id": identifier,
                "title": "Gentle rain" if sound else "Cloud study",
                "duration": 3 if sound else None, "preview_url": audio if sound else image,
            }]

        self.enterContext(patch("media_search.providers.search", side_effect=results))
        self.enterContext(patch("media_search.oauth.connected", return_value=True))
        self.enterContext(patch("media_search.providers.import_media", side_effect=original))
        # Openverse previews come from this site, which relays the thumbnail.
        self.enterContext(patch("media_search.providers.artwork_thumbnail", return_value=(png_upload().read(), "image/png")))

        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 375, "height": 780})
            relayed = self.origin + reverse("dashboard:media-preview", args=[self.player.pk, ART_ID])
            await page.route(audio, lambda route: route.fulfill(content_type="audio/wav", body=tone_upload().read()))

            await page.get_by_role("button", name="Add a layer").click()
            await page.get_by_role("button", name="Create new sound").click()
            # The new sound is made on the room's own card, not a separate one.
            card = page.locator("[data-live-mix]")
            await expect(card.get_by_label("Sound title")).to_be_visible()
            await expect(page.locator("[data-create]")).to_have_count(0)
            await expect(card.get_by_role("button", name="Add to favourite sounds")).to_have_count(0)
            upload = card.locator("[data-room-action]")
            await expect(upload).to_be_disabled()
            picker = page.locator("[data-media-picker]")

            async def search(term):
                await picker.get_by_role("searchbox").fill(term)
                await picker.get_by_role("button", name="Search", exact=True).click()

            await card.locator("label:has([data-room-input=sound])").click()
            await picker.locator("[data-media-search]").click()
            await search("offline")
            await expect(picker.locator("[data-media-status]")).to_contain_text("unavailable")
            await expect(picker.get_by_role("button", name="Upload file")).to_be_enabled()
            await search("rain")
            await expect(picker.locator("audio")).to_have_attribute("src", audio)
            await expect(picker.locator("[data-media-results]")).to_contain_text("Rain recorder")
            await expect(picker.locator("[data-media-license]")).to_have_text("CC BY")
            await picker.locator("audio").evaluate("node => node.play()")
            await picker.get_by_role("button", name="Use sound").click()
            await expect(picker).to_be_hidden()
            await expect(card.get_by_label("Sound title")).to_have_value("Gentle rain")
            await card.get_by_label("Sound title").fill("Rain in the hills")

            await card.locator("label:has([data-room-input=artwork])").click()
            await picker.locator("[data-media-search]").click()
            await expect(picker.locator("audio")).to_have_count(0)
            await search("clouds")
            await expect(picker.locator("img")).to_have_attribute("src", relayed)
            # decode() rejects unless the relayed thumbnail really loads.
            self.assertGreater(await picker.locator("img").evaluate("img => img.decode().then(() => img.naturalWidth)"), 0)
            await expect(picker.locator("[data-media-results]")).to_contain_text("Cloud photographer")
            await expect(picker.locator("[data-media-attribution]")).to_have_text("Rain & clouds <openverse>")
            self.assertTrue(await picker.locator(".modal-box").evaluate("box => box.scrollWidth <= box.clientWidth"))
            await picker.get_by_role("button", name="Use artwork").click()

            # Backing out of a replacement must retain both existing selections.
            await card.locator("label:has([data-room-input=sound])").click()
            await page.keyboard.press("Escape")
            await expect(picker).to_be_hidden()
            await expect(card.get_by_label("Sound title")).to_have_value("Rain in the hills")
            tag = card.get_by_label("Add a tag")
            await tag.fill("Drizzle")
            await tag.press("Enter")
            await card.get_by_label("Story").fill("Soft rain on the hill path.")
            await expect(upload).to_be_enabled()
            async with page.expect_response(self.url("media-import")) as created:
                await upload.click()
            response = await created.value
            self.assertEqual(response.status, 201, await response.text())
            body = await response.json()
            self.assertTrue(body["added"])
            await expect(card.get_by_role("slider", name="Gain for Rain in the hills")).to_be_visible()
            for provider in ("freesound", "openverse"):
                await expect(card.get_by_text(f"Rain & clouds <{provider}>", exact=True)).to_be_visible()
            sound = await Sound.objects.aget(pk=body["sound_id"], private_player=self.player)
            self.assertEqual((sound.title, sound.flavor), ("Rain in the hills", "Soft rain on the hill path."))
            self.assertEqual(sound.created_by_id, self.player.manager.user_id)
            self.assertEqual([tag async for tag in sound.tags.values_list("name", flat=True)], ["Drizzle"])

            # The manager's own sound keeps editable words; Save waits for a change.
            await expect(card.get_by_label("Sound title")).to_have_value("Rain in the hills")
            await expect(upload).to_be_disabled()
            await card.get_by_label("Sound title").fill("Rain over the hills")
            await expect(upload).to_be_enabled()
            edit_url = self.origin + reverse("dashboard:library-edit", args=[self.player.pk, sound.pk])
            async with page.expect_response(edit_url) as saved:
                await upload.click()
            self.assertEqual((await saved.value).status, 200)
            await expect(upload).to_be_disabled()
            await sound.arefresh_from_db()
            self.assertEqual(sound.title, "Rain over the hills")
            credits = sound.media_imports.values_list("provider", "provider_id")
            self.assertEqual({pair async for pair in credits}, {("freesound", "42"), ("openverse", ART_ID)})
