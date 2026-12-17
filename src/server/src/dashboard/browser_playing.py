"""Opt-in Chromium test using the dashboard's loopback ASGI server. See README.md."""

import asyncio
import os
from datetime import datetime
from shutil import which
from unittest.mock import patch

from django.conf import settings
from django.test import Client, TransactionTestCase, override_settings
from django.urls import reverse
from django_vite.core.asset_loader import DjangoViteAssetLoader
from playwright.async_api import async_playwright, expect

from core.models import Manager, Player, Prediction, Sound, User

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
        sound = Sound.objects.create(title="Rain", published=True, embeddings=[0] * 5)
        mix = Prediction.new()
        mix.add_layer(sound.pk, .5)
        self.player = Player.objects.create(
            name="Hall", manager=Manager.objects.create(name="Venue", user=user), playing=mix,
        )
        self.player.program.collection.add(sound)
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
        return (await response.json())["expected"]["control_hold_until"]

    async def test_control_across_sessions(self):
        async with local_server() as self.origin, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
                or which("chromium") or which("google-chrome"),
            )
            desktop = await self.open_page(browser, self.sessions[0], timezone_id="America/Edmonton")
            mobile = await self.open_page(
                browser, self.sessions[1], timezone_id="Asia/Kathmandu", has_touch=True,
                viewport={"width": 375, "height": 812}, reduced_motion="reduce",
            )
            switch = desktop.get_by_role("switch", name="Algorithm")
            remote = mobile.get_by_role("switch", name="Algorithm")
            await expect(switch).to_be_checked()
            await expect(remote).to_be_checked()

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
            await expect(remote).not_to_be_checked()
            await expect(mobile.locator("[data-control-mode]")).to_have_text("Algorithm off · you control the mix")
            self.assertEqual(await remote.evaluate("el => el.getAnimations({ subtree: true }).length"), 0)
            await expect(switch).to_be_enabled()
            await expect(switch).to_be_focused()
            await desktop.keyboard.press("Enter")
            await expect(desktop.locator("[data-command-status]")).to_contain_text(
                "The algorithm may change the mix on its next cycle."
            )
            await expect(remote).to_be_checked()

            gain = desktop.get_by_role("slider", name="Gain for Rain")
            await expect(gain).to_be_enabled()
            initial = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            await expect(mobile.locator("[data-control-mode] time")).to_have_attribute("datetime", initial)
            edited = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            self.assertGreater(datetime.fromisoformat(edited), datetime.fromisoformat(initial))
            await expect(mobile.get_by_role("slider", name="Gain for Rain")).to_have_value("0.52")
            until = await self.hold_after(desktop, "extend", desktop.get_by_role("button", name="Extend").click)
            self.assertGreater(datetime.fromisoformat(until), datetime.fromisoformat(edited))
            for page in (desktop, mobile):
                # Edits seconds apart can render the same minute. Check the exact instant too.
                mode = page.locator("[data-control-mode]")
                await expect(mode.locator("time")).to_have_attribute("datetime", until)
                local = await page.evaluate(
                    "iso => new Date(iso).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'})", until,
                )
                await expect(mode).to_have_text(f"You're in control until {local} · then the algorithm resumes")
                await expect(page.get_by_role("switch", name="Algorithm")).to_be_checked()
            await mobile.get_by_role("button", name="Return now").tap()
            await expect(desktop.locator("[data-control-mode]")).to_have_text("Algorithm on · listeners steer the mix")
            await remote.tap()
            await expect(switch).not_to_be_checked()
            await expect(remote).to_be_enabled()
            await switch.click()
            await expect(remote).to_be_checked()
            await expect(mobile.locator("[data-command-status]")).to_be_empty(timeout=1500)
            await browser.close()
