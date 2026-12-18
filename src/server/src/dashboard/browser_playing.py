"""Opt-in Chromium test using the dashboard's loopback ASGI server. See README.md."""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime
from shutil import which
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_vite.core.asset_loader import DjangoViteAssetLoader
from playwright.async_api import async_playwright, expect

from core.models import Manager, Player, Prediction, Sound, SpatialSpeaker, User
from receivers.models import ReceiverStatus

from .browser_gate import local_server


@override_settings(
    DEBUG=True, ALLOWED_HOSTS=["127.0.0.1"], OPERATOR_DASHBOARD_ENABLED=True,
    SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
    DJANGO_VITE={"default": {**settings.DJANGO_VITE["default"], "dev_mode": False}},
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class PlayingBrowserTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(patch.object(DjangoViteAssetLoader, "_instance", None))
        user = User.objects.create_user(username="operator", email="operator@example.org")
        sound = Sound.objects.create(title="Rain", published=True, file="sounds/rain.wav", embeddings=[0] * 5)
        mix = Prediction.new()
        mix.add_layer(sound.pk, .5)
        self.player = Player.objects.create(
            name="Hall", manager=Manager.objects.create(name="Venue", user=user), playing=mix,
        )
        self.player.program.collection.add(sound)
        self.vote_path = self.player.program.get_absolute_url()
        self.errors = []
        self.sessions = (Client(), Client())
        for session in self.sessions:
            session.force_login(user)

    def url(self, route):
        return self.origin + reverse(f"dashboard:{route}", args=[self.player.pk])

    async def open_page(self, browser, session, **options):
        context = await browser.new_context(service_workers="block", locale="en-US", **options)
        await context.route("**/*", lambda route: (
            route.continue_() if route.request.url.startswith(self.origin + "/") else route.abort()
        ))
        cookie = settings.SESSION_COOKIE_NAME
        await context.add_cookies([{"name": cookie, "value": session.cookies[cookie].value, "url": self.origin}])
        page = await context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.set_default_timeout(7500)
        await page.goto(self.url("player"))
        await expect(page.locator("#page-loader")).to_be_hidden()
        await expect(page.locator("[data-connection]")).to_have_text("Dashboard connected")
        return page

    async def hold_after(self, page, route, action):
        async with page.expect_response(self.url(route)) as pending:
            await action()
        response = await pending.value
        self.assertEqual(response.status, 200)
        await expect(page.get_by_role("switch", name="Manual control")).to_be_enabled()
        return (await response.json())["expected"]["control_hold_until"]

    @asynccontextmanager
    async def browser(self):
        async with local_server() as self.origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
                or which("chromium") or which("google-chrome"),
            )
            try:
                yield browser
                self.assertEqual(self.errors, [])
            finally:
                await browser.close()

    async def test_tabs_follow_last_press_and_recover_from_restored_radio(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            group = page.locator("[data-dashboard-tabs]")
            system = group.get_by_role("radio", name="SYSTEM")
            playing = group.get_by_role("radio", name="PLAYING")
            library = group.get_by_role("radio", name="LIBRARY")
            requests = []
            page.on("request", lambda request: requests.append(request.url))

            async def settled(tab):
                await expect(group).to_have_attribute("data-home-tab-loaded", tab)
                await expect(group.get_by_role("radio", name=tab.upper())).to_be_checked()
                await expect(page.locator(f'[data-dashboard-tab="{tab}"]')).to_be_visible()
                await page.wait_for_function("""() => {
                    const radio = document.querySelector('[data-home-tab]:checked').getBoundingClientRect();
                    const marker = document.querySelector('[data-home-tab-marker]').getBoundingClientRect();
                    return !document.getElementById('tab_content').inert
                        && Math.abs(marker.left - (radio.left + radio.width / 2)) < 2;
                }""")

            # A radio can already be checked without the matching panel (e.g.
            # browser form restoration). A click must still open SYSTEM.
            await system.evaluate("tab => { tab.checked = true }")
            await system.click()
            await settled("system")
            await system.click()
            await system.press("ArrowRight")
            await settled("playing")
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            self.assertEqual(requests.count(self.url("system")), 1)

            # Return to the active card before LIBRARY arrives, then supersede
            # another slow load with SYSTEM. Neither must refetch the card.
            await page.get_by_role("tab", name="Mixes").click()
            release = asyncio.Event()

            async def slow_library(route):
                await release.wait()
                await route.continue_()

            await page.route(self.url("library"), slow_library)
            try:
                async with page.expect_request(self.url("library")):
                    await library.click()
                await library.click()
                await playing.click()
                await settled("playing")
                await expect(page.locator("[data-saved]")).to_be_visible()
                self.assertEqual(requests.count(self.url("playing")), 1)
                async with page.expect_request(self.url("library")):
                    await library.click()
                await system.click()
                await settled("system")
            finally:
                release.set()
            self.assertEqual(requests.count(self.url("library")), 2)
            await playing.click()
            await settled("playing")
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()

    async def test_card_survives_a_delayed_dashboard_bundle_on_direct_visit(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            await expect(page.locator("[data-live-mix] [data-core-card]")).to_be_visible()
            release = asyncio.Event()

            async def hold_bundle(route):
                await release.wait()
                await route.continue_()

            await page.route("**/vite/index-*.js", hold_bundle)
            try:
                await page.reload(wait_until="commit")
                await expect(page.locator("[data-empty-mix]")).to_be_visible()
                await expect(page.locator("[data-room-title]")).to_have_text("Loading mix…")
            finally:
                release.set()
            await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            await expect(page.locator("[data-live-mix] [data-core-card]")).to_have_count(1)

    async def test_sleeping_player_opens_with_controls_and_can_wake_mute_pause_and_turn_off(self):
        self.player.playing = Prediction.new()
        await self.player.asave(update_fields=["playing"])
        async with self.browser() as browser:
            page = await self.open_page(
                browser, self.sessions[0], viewport={"width": 390, "height": 844}, color_scheme="dark",
            )
            card = page.locator("[data-empty-mix]")
            layer = page.get_by_role("slider", name="Gain for Rain")
            await expect(card).to_be_visible()
            await expect(card).to_contain_text("Sleeping")
            await expect(page.get_by_role("link", name="Open voting page")).to_have_attribute(
                "href", self.origin + self.vote_path,
            )
            await page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
            await page.get_by_role("button", name="Copy vote link").click()
            await expect(page.locator("[data-copy-vote]")).to_have_text("Link copied")
            copied = await page.evaluate("navigator.clipboard.readText()")
            self.assertEqual(copied, await page.locator("[data-share-vote] a").get_attribute("href"))
            self.assertNotIn(self.player.token, copied)

            async def press(route, name):
                await self.hold_after(page, route, page.get_by_role("button", name=name, exact=True).click)

            await press("wake", "Wake player")
            await expect(layer).to_be_visible()
            await expect(card).to_be_hidden()
            await press("mute", "Mute")
            await expect(page.locator("[data-muted-message]")).to_be_visible()
            level = await layer.get_attribute("aria-valuenow")
            await page.reload()
            await expect(page.locator("[data-connection]")).to_have_text("Dashboard connected")
            await expect(layer).to_have_attribute("aria-valuenow", level)
            await press("mute", "Unmute")
            await press("stop", "Pause")
            await expect(card).to_contain_text("Paused")
            await press("resume", "Resume this Cosound")
            await expect(layer).to_have_attribute("aria-valuenow", level)
            await press("sleep", "Sleep")
            await expect(card).to_contain_text("Sleeping")
            await press("off", "Turn off")
            await expect(card).to_contain_text("Player off")
            await expect(page.get_by_role("switch")).to_be_checked()
            await press("wake", "Turn on")
            await expect(page.get_by_role("switch")).not_to_be_checked()
            await expect(layer).to_be_visible()
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    async def test_control_across_sessions(self):
        async with self.browser() as browser:
            desktop = await self.open_page(browser, self.sessions[0], timezone_id="America/Edmonton")
            mobile = await self.open_page(
                browser, self.sessions[1], timezone_id="Asia/Kathmandu", has_touch=True,
                viewport={"width": 375, "height": 812}, reduced_motion="reduce",
            )
            switch = desktop.get_by_role("switch", name="Manual control")
            remote = mobile.get_by_role("switch", name="Manual control")
            for page in (desktop, mobile):
                await expect(page.locator("[data-playing] [data-post-announcer]")).to_have_count(0)
                await expect(page.get_by_role("switch")).to_have_count(1)
                await expect(page.get_by_role("switch", name="Manual control")).not_to_be_checked()
                await expect(page.locator("[data-control-mode]")).to_have_text("Algorithmic control on")
                self.assertTrue(await page.locator("[data-playing]").evaluate("""root => {
                    const bounds = selector => root.querySelector(selector).getBoundingClientRect();
                    const control = bounds('[role=switch]');
                    return bounds('[data-player-name]').bottom <= control.top
                        && control.bottom <= bounds('[data-room-card]').top;
                }"""))

            # Hold the first POST so the pending state is observable even on loopback.
            resume = asyncio.Event()

            async def pause(route):
                await resume.wait()
                await route.continue_()

            await desktop.route(self.url("algorithm"), pause, times=1)
            await switch.press("Space")
            try:
                await expect(switch).to_be_disabled()
                await expect(switch.locator("[data-algorithm-spinner]")).to_be_visible()
            finally:
                resume.set()
            await expect(remote).to_be_checked()
            await expect(mobile.locator("[data-control-mode]")).to_have_text("Manual control on")
            await expect(mobile.locator("[data-hold-actions]")).to_be_hidden()
            self.assertEqual(await remote.evaluate("el => el.getAnimations({ subtree: true }).length"), 0)
            await expect(switch).to_be_enabled()
            await expect(switch).to_be_focused()
            await desktop.keyboard.press("Enter")
            await expect(desktop.locator("[data-command-status]")).to_contain_text(
                "The algorithm may change the mix on its next cycle."
            )
            await expect(remote).not_to_be_checked()

            await expect(switch).to_be_enabled()
            gain = desktop.get_by_role("slider", name="Gain for Rain")
            await expect(gain).to_be_enabled()
            initial = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            await expect(mobile.locator("[data-hold-actions] time")).to_have_attribute("datetime", initial)
            edited = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            self.assertGreater(datetime.fromisoformat(edited), datetime.fromisoformat(initial))
            remote_gain = mobile.get_by_role("slider", name="Gain for Rain")
            await expect(remote_gain).to_have_attribute("aria-valuenow", "52")
            await expect(gain).to_be_focused()
            until = await self.hold_after(desktop, "extend", desktop.get_by_role("button", name="Extend").click)
            self.assertGreater(datetime.fromisoformat(until), datetime.fromisoformat(edited))
            for page in (desktop, mobile):
                # Edits seconds apart can render the same minute. Check the exact instant too.
                timer = page.locator("[data-hold-actions] time")
                await expect(timer).to_have_attribute("datetime", until)
                local = await page.evaluate(
                    "iso => new Date(iso).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'})", until,
                )
                await expect(timer).to_have_text(local)
                await expect(page.locator("[data-control-mode]")).to_have_text("Manual control on")
                await expect(page.get_by_role("switch", name="Manual control")).to_be_checked()
            await self.hold_after(mobile, "return-to-algorithm", mobile.get_by_role("button", name="Return now").tap)
            await expect(desktop.locator("[data-control-mode]")).to_have_text("Algorithmic control on")
            await expect(switch).not_to_be_checked()

            # A timed hold is already manual. Keep manual clears the deadline,
            # while pressing the switch returns control to the algorithm.
            await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            keep = mobile.get_by_role("button", name="Keep manual")
            await expect(keep).to_be_visible()
            self.assertIsNone(await self.hold_after(mobile, "algorithm", keep.tap))
            await expect(desktop.locator("[data-hold-actions]")).to_be_hidden()
            await expect(switch).to_be_checked()
            await expect(remote).to_be_checked()
            await self.hold_after(desktop, "algorithm", switch.click)
            await expect(remote).not_to_be_checked()
            await expect(mobile.locator("[data-command-status]")).to_be_empty(timeout=1500)

            await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            await expect(keep).to_be_visible()
            await self.hold_after(mobile, "algorithm", remote.tap)
            await expect(switch).not_to_be_checked()
            await expect(desktop.locator("[data-hold-actions]")).to_be_hidden()
            await expect(desktop.locator("[data-control-mode]")).to_have_text("Algorithmic control on")

    async def test_conflicting_fader_drag_does_not_overwrite_the_other_session(self):
        async with self.browser() as browser:
            first = await self.open_page(browser, self.sessions[0])
            second = await self.open_page(browser, self.sessions[1])
            slider = second.get_by_role("slider", name="Gain for Rain")
            await expect(slider).to_have_attribute("aria-valuenow", "50")

            # Leave the pointer down across another manager session's edit.
            # The original precondition must survive a live state refresh.
            box = await slider.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            await second.mouse.move(x, y)
            await second.mouse.down()
            try:
                await self.hold_after(first, "gain", lambda: first.get_by_role("slider").press("ArrowRight"))
                await expect(slider).to_have_attribute("aria-valuenow", "51")
                async with second.expect_response(self.url("gain")) as conflict:
                    await second.mouse.move(x - 30, y)
                self.assertEqual((await conflict.value).status, 409)
                await expect(second.locator("[data-command-status]")).to_contain_text("changed")
                await expect(slider).to_have_attribute("aria-valuenow", "51")
                await second.mouse.move(x - 50, y)
            finally:
                await second.mouse.up()
            await expect(second.get_by_role("switch")).to_be_enabled()
            await expect(slider).to_have_attribute("aria-valuenow", "51")
            epoch = self.player.playback_sync["epoch"]
            await self.player.arefresh_from_db()
            self.assertEqual(self.player.playback_sync["epoch"], epoch)
            self.assertEqual(self.player.playing.layers[0].sound_gain, .51)

    async def test_room_card_and_private_mix(self):
        private = await Sound.objects.acreate(
            title="Forest", flavor="Dawn in the woods", private_player=self.player, embeddings=[0] * 5,
        )
        instance = uuid4()
        await SpatialSpeaker.objects.acreate(
            player=self.player, instance_id=instance, channel=0, name="Front", x=.2, y=.3, last_seen=timezone.now(),
        )
        await ReceiverStatus.objects.acreate(
            player=self.player, instance_id=instance, software_version="1", sent_at=1,
            revision=self.player.playback_sync["revision"], audible=[self.player.playing.layers[0].sound_id],
            assets=[{"sound_id": private.pk, "state": "failed", "error": "Download failed"}],
        )
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 375, "height": 812})
            status = page.locator("[data-current-track-status]")
            await expect(status).to_contain_text("Confirmed on 1 of 1 receiver")
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

            # The square artwork must shrink with the deck, or its bottom
            # and right controls get clipped on phones.
            figure = page.locator("[data-room-card] figure")
            await expect(figure).to_be_visible()
            self.assertTrue(await figure.evaluate("""el => {
                const bounds = el.getBoundingClientRect();
                const carousel = el.querySelector('.carousel').getBoundingClientRect();
                return carousel.width <= bounds.width && carousel.height <= bounds.height;
            }"""))
            await page.get_by_role("button", name="Add to favourite sounds").click()
            await expect(page.get_by_role("button", name="Remove from favourite sounds")).to_be_visible()
            await page.get_by_role("button", name="Add a layer").click()
            picker = page.locator("[data-sound-picker]")
            search = picker.get_by_role("searchbox")
            choice = picker.locator(f'[data-add-sound="{private.pk}"]')
            await search.fill("missing")
            await expect(choice).to_be_hidden()
            await search.fill("FORe")
            await expect(choice).to_contain_text(private.title)
            await self.hold_after(page, "add", choice.click)
            await expect(picker).to_be_hidden()

            # Remount over HTMX. The earlier receiver confirmation no longer
            # applies to this revision. Changing layers changes the report.
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.locator("[data-system]")).to_be_visible()
            await page.get_by_role("radio", name="PLAYING").click()
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            await expect(status).to_contain_text("Scheduled · 1 pending")
            second = page.get_by_role("button", name="2", exact=True)
            await second.click()
            await expect(page.get_by_text(private.flavor, exact=True)).to_be_visible()
            await expect(status).to_contain_text("1 failed")
            await expect(page.get_by_text("Player only", exact=True)).to_be_visible()
            await expect(page.get_by_role("button", name="Add to favourite sounds")).to_have_count(0)
            await page.get_by_text("Receivers", exact=True).click()
            await expect(page.locator("[data-receiver-details]")).to_contain_text("Download failed")

            async def press(route, label):
                await self.hold_after(page, route, page.get_by_role("button", name=label, exact=True).click)

            await press("gains", "Mute this layer")
            await press("gains", "Unmute this layer")
            await press("gains", "Isolate this layer")
            await self.player.arefresh_from_db()
            self.assertEqual([layer.sound_gain for layer in self.player.playing.layers], [0, 1])
            await press("gains", "Stop isolating this layer")
            await press("gains", "Lower all Sounds")
            await expect(page.get_by_role("slider", name="Gain for Forest")).to_have_attribute("aria-valuenow", "90")

            await page.get_by_role("button", name="Save this Cosound").click()
            name = page.locator("[data-save-dialog]").get_by_label("Mix name")
            await expect(name).to_have_value(self.player.name)
            await name.fill("Rainforest")
            await press("save-mix", "Save mix")
            await press("remove", "Remove current layer")
            await expect(second).to_have_count(0)

            await page.get_by_text("Mixes", exact=True).click()
            saved = page.locator("[data-saved]")
            await expect(saved).to_contain_text("Rainforest")
            await saved.select_option(index=1)
            await self.hold_after(page, "load-mix", page.locator("[data-action=load]").click)
            await expect(second).to_be_visible()
            await press("stop", "Pause this Cosound")
            await expect(page.get_by_role("slider")).to_have_count(0)
            await press("resume", "Resume this Cosound")
            await expect(second).to_be_visible()
            await self.player.arefresh_from_db()
            self.assertEqual(self.player.playing.layers[1].sound_id, private.pk)
