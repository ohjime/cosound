"""Real HTMX tab exits, slow feedback and recovery on the loopback server."""

import asyncio

from playwright.async_api import expect

from .browser_playing import DashboardBrowserCase


class DashboardTabBrowserTests(DashboardBrowserCase):
    async def test_slow_system_fades_loader_out_before_entry(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 390, "height": 844})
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
