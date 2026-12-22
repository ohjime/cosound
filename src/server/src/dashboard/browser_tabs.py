"""Real HTMX tab exits, slow feedback and recovery on the loopback server."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.management import call_command
from django.test import override_settings
from playwright.async_api import expect

from .browser_playing import DashboardBrowserCase


class DashboardTabBrowserTests(DashboardBrowserCase):
    async def test_algorithm_and_nfc_tabs_mount_without_breaking_existing_tabs(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 375, "height": 812},
                                        reduced_motion="reduce")
            group = page.locator("[data-dashboard-tabs]")
            await expect(group.get_by_role("radio")).to_have_count(5)
            self.assertTrue(await page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ))
            for label in ("ALGORITHM", "NFC", "SYSTEM", "LIBRARY", "PLAYING"):
                await group.get_by_role("radio", name=label, exact=True).click()
                await expect(group).to_have_attribute("data-home-tab-loaded", label.lower())
                await expect(page.locator(f'[data-dashboard-tab="{label.lower()}"]')).to_be_visible()
                await expect(group.get_by_role("radio", name=label, exact=True)).to_be_checked()
                self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    async def test_slow_system_fades_loader_out_before_entry(self):
        # The normal browser fixture skips Django's extra filename hash.
        # Collect to a private directory, then serve those files on loopback.
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(
            DEBUG=False,
            STORAGES={
                **settings.STORAGES,
                "staticfiles": {
                    "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
                    "OPTIONS": {"location": root},
                },
            },
        ))
        await asyncio.to_thread(call_command, "collectstatic", interactive=False, verbosity=0)
        async with self.browser() as browser:
            # Outside debug mode the socket requires HTTPS or an explicit
            # trusted origin. Allow only this test server's ephemeral port.
            self.enterContext(override_settings(STATICFILES_DIRS=[root], CSRF_TRUSTED_ORIGINS=[self.origin]))
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 390, "height": 844})
            # The lazy dashboard imports the entry too. Both references must
            # resolve to the same URL or Chromium installs two tab controllers.
            manifest = Path(settings.DJANGO_VITE["default"]["manifest_path"])
            entry = json.loads(manifest.read_text())["assets/js/main.js"]["file"]
            vite_url = settings.STATIC_URL + entry
            entry_urls = {vite_url, staticfiles_storage.url(entry)}
            resources = await page.evaluate("""performance.getEntriesByType('resource')
                .map(resource => new URL(resource.name).pathname)""")
            self.assertEqual([url for url in resources if url in entry_urls], [vite_url])
            panel = page.locator("#tab_content")
            loader = page.locator("[data-dashboard-loader]")
            release = asyncio.Event()

            async def hold(route):
                await release.wait()
                await route.continue_()

            await page.route(self.url("system"), hold)
            await panel.evaluate("""panel => {
                const loader = document.querySelector('[data-dashboard-loader]');
                window.tabEvents = {};
                new MutationObserver(() => {
                    window.tabEvents[panel.dataset.homeTabPhase] = performance.now();
                }).observe(panel, {attributes: true, attributeFilter: ['data-home-tab-phase']});
                panel.addEventListener('htmx:afterSwap', () => {
                    window.tabEvents.loaderAtSwap = getComputedStyle(loader).opacity;
                }, {once: true});
                panel.addEventListener('animationstart', event => {
                    if (event.target === panel) window.tabEvents.entered = true;
                });
            }""")
            try:
                await page.get_by_role("radio", name="SYSTEM").click()
                await expect(panel).to_have_attribute("aria-busy", "true")
                await expect(loader).to_be_hidden()
                await expect(panel).to_have_css("opacity", "0")
                await expect(loader).to_have_css("opacity", "1")
                await expect(loader).to_have_text("Loading contents")
                await expect(loader.locator("i")).to_have_count(3)
                await expect(loader.locator("i").first).to_have_css("animation-name", "dashboard-dot")
            finally:
                release.set()
            await expect(page.locator('[data-dashboard-tab="system"]')).to_be_visible()
            await expect(loader).to_be_hidden()
            await expect(panel).to_have_css("opacity", "1")
            await expect(page.locator("[data-dashboard-tabs]")).to_have_attribute("data-home-tab-loaded", "system")
            await expect(page.get_by_role("radio", name="SYSTEM")).to_be_checked()
            await expect(page.locator("[data-home-tab-status]")).to_have_text("SYSTEM loaded")
            await expect(page.locator("[data-tab-recovery]")).to_be_hidden()
            events = await page.evaluate("window.tabEvents")
            self.assertGreaterEqual(events["waiting"] - events["loading"], 1950)
            self.assertGreaterEqual(events["entering"] - events["leaving"], 125)
            self.assertEqual(events["loaderAtSwap"], "0")
            self.assertTrue(events["entered"])

    async def test_unavailable_tab_keeps_draft_and_allows_retry_without_motion(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], reduced_motion="reduce")
            await page.locator("[data-post-edit]").click()
            size = page.locator("[data-post-editor] [name=article_font_size]")
            await size.fill("27")
            await expect(page.locator("[data-post-tools] header h2")).to_have_text("Unsaved Changes")
            await page.route(self.url("system"), lambda route: route.fulfill(status=503), times=1)
            page.on("dialog", lambda dialog: dialog.accept())
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.locator("[data-home-tab-status]")).to_contain_text("503")
            link = page.get_by_role("link", name="Open SYSTEM as a page")
            self.assertEqual(await link.evaluate("el => el.href"), self.url("system"))
            await expect(page.get_by_role("radio", name="PLAYING")).to_be_checked()
            await expect(size).to_have_value("27")
            await expect(size).to_be_editable()
            await page.locator("[data-tab-retry]").click()
            await expect(page.locator('[data-dashboard-tab="system"]')).to_be_visible()
            await expect(page.locator("[data-tab-recovery]")).to_be_hidden()
            await expect(page.locator("#tab_content")).to_have_css("animation-name", "none")

    async def test_expired_session_offers_working_player_gate(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            await expect(page.locator("[data-post-fields]")).to_be_visible()
            await page.context.clear_cookies()
            await page.get_by_role("radio", name="LIBRARY").click()
            await expect(page.get_by_role("radio", name="PLAYING")).to_be_checked()
            await page.get_by_role("link", name="Open player sign-in").click()
            await expect(page).to_have_url(self.url("player"))
            await expect(page.locator("#manager-login input[name=email]")).to_be_visible()
