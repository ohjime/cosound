"""Opt-in loopback Chromium test. See dashboard/README.md."""

from shutil import which
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_vite.core.asset_loader import DjangoViteAssetLoader
from playwright.async_api import async_playwright, expect

from core.models import Manager, Player, Sound, SpatialSpeaker, User
from library.test_new_sounds import tone_upload
from receivers.models import Receiver, ReceiverStatus


@override_settings(
    DEBUG=True, OPERATOR_DASHBOARD_ENABLED=True, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
    DJANGO_VITE={"default": {**settings.DJANGO_VITE["default"], "dev_mode": False}},
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class LibraryBrowserTests(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def setUp(self):
        self.enterContext(patch.object(DjangoViteAssetLoader, "_instance", None))
        user = User.objects.create_user(username="operator", email="operator@example.org")
        self.client.force_login(user)
        self.player = Player.objects.create(
            manager=Manager.objects.create(user=user, name="Venue"), name="Hall", bio="Our post",
        )

        instance = uuid4()
        receiver, _ = Receiver.provision(player=self.player, name="Test speaker")
        receiver.instance_id = instance
        receiver.save(update_fields=["instance_id"])
        SpatialSpeaker.objects.create(
            player=self.player, instance_id=instance, channel=0, name="Front", x=.2, y=.3, last_seen=timezone.now(),
        )
        ReceiverStatus.objects.create(
            player=self.player, instance_id=instance, receiver=receiver, software_version="1",
            assets=[], audible=[], sent_at=1,
        )

    async def test_card_maker(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=which("chromium") or which("google-chrome"))
            context = await browser.new_context(
                reduced_motion="reduce", service_workers="block", viewport={"width": 388, "height": 844},
            )
            await context.route("**/*", lambda route: (
                route.continue_() if route.request.url.startswith(self.live_server_url + "/") else route.abort()
            ))
            await context.route_web_socket("**/*", lambda socket: None)
            cookie = settings.SESSION_COOKIE_NAME
            await context.add_cookies([{
                "name": cookie, "value": self.client.cookies[cookie].value, "url": self.live_server_url,
            }])
            page = await context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(7500)
            await page.goto(self.live_server_url + reverse("dashboard:player", args=[self.player.pk]))
            await page.locator("#page-loader").wait_for(state="hidden")
            await page.get_by_role("radio", name="LIBRARY").click()
            await page.get_by_text("New sound", exact=True).first.click()
            await page.get_by_label("Sound title").fill("Sea spray")
            await page.locator("input[name=file]").set_input_files({
                "name": "sea.wav", "mimeType": "audio/wav", "buffer": tone_upload().read(),
            })
            await expect(page.get_by_label("Loop crossfade")).to_be_visible()
            await page.get_by_role("button", name="Preview", exact=True).click()
            await page.get_by_role("button", name="Pause preview").click()
            await page.locator("[data-trim-handle=start]").press("PageUp")
            await page.get_by_label("Loop crossfade").press("ArrowRight")
            await page.get_by_label("Loudness target").press("ArrowRight")
            # Keep the local crop and files when storage is temporarily unavailable.
            await page.route("**/library/create/", lambda route: route.fulfill(
                status=503, json={"error": "Storage unavailable."},
            ), times=1)
            await page.get_by_role("button", name="Create & add to mix").click()
            await expect(page.locator("[data-upload-status]")).to_contain_text("Storage unavailable")
            await page.get_by_role("button", name="Retry create & add").click()
            await expect(page.get_by_role("button", name="In mix", exact=True)).to_be_visible()
            await expect(page.locator("[data-sounds]")).to_contain_text("Sea spray")
            sound = await Sound.objects.aget(private_player=self.player)
            self.assertAlmostEqual(sound.trim_start, .5)
            self.assertAlmostEqual(sound.loop_crossfade, .01)
            await ReceiverStatus.objects.aupdate(assets=[{"sound_id": sound.pk, "state": "conditioning"}])
            await page.get_by_text("Receiver progress").click()
            await expect(page.locator("[data-receiver-details]")).to_contain_text("Test speaker")
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            await page.get_by_label("Filter sounds").select_option("program")
            await expect(page.locator("[data-no-results]")).to_be_visible()
            await page.get_by_role("button", name="Posts", exact=True).click()
            await expect(page.get_by_text("Our post")).to_be_visible()
            await page.get_by_role("button", name="Mixes", exact=True).click()
            await page.get_by_role("button", name="Save current mix").click()
            dialog = page.locator("[data-save-dialog]")
            await expect(dialog.get_by_label("Mix name")).to_have_value(self.player.name)
            await dialog.get_by_label("Mix name").fill("Dawn")
            await dialog.get_by_role("button", name="Save mix").click()
            await expect(dialog).to_be_hidden()
            await expect(page.locator("[data-mix-list]")).to_contain_text("Dawn")
            await expect(page.get_by_role("button", name="Load mix")).to_be_enabled()
            await page.get_by_role("radio", name="PLAYING").click()
            await expect(page.get_by_role("switch", name="Manual control")).to_be_enabled()
            await page.get_by_role("button", name="Remove current layer").click()
            await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            await expect(page.get_by_role("button", name="Choose sound from library")).to_be_visible()
            await expect(page.get_by_role("button", name="Create new sound")).to_be_visible()
            await page.reload()
            await expect(page.locator("[data-live-mix] .empty-layer-galaxy")).to_be_visible()
            await page.get_by_role("radio", name="LIBRARY").click()
            await page.get_by_role("button", name="Add to mix", exact=True).click()
            await expect(page.get_by_role("button", name="In mix", exact=True)).to_be_visible()
            await page.get_by_text("Receiver progress").click()
            await expect(page.locator("[data-receiver-details]")).to_contain_text("Sea spray · conditioning")
            await page.get_by_role("button", name="Mixes", exact=True).click()
            await expect(page.get_by_text("Dawn", exact=False)).to_be_visible()
            await page.get_by_role("button", name="Load mix").click()
            await expect(page.locator("[data-library-status]")).to_contain_text("Saved mix scheduled")
            self.assertEqual(errors, [])
            await browser.close()
