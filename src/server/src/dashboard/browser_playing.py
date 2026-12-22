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
from vote.models import Vote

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
class DashboardBrowserCase(TransactionTestCase):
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

    async def hold_after(self, page, route, action, *, system=False):
        async with page.expect_response(self.url(route)) as pending:
            await action()
        response = await pending.value
        self.assertEqual(response.status, 200)
        if system:
            await expect(page.locator("[data-room-actions]")).to_be_enabled()
        else:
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
                # Let outstanding local state and editor requests finish before
                # closing Chromium and shutting down the loopback server.
                await asyncio.gather(*(
                    page.wait_for_load_state("networkidle")
                    for context in browser.contexts for page in context.pages
                ))
                self.assertEqual(self.errors, [])
            finally:
                await browser.close()


class PlayingBrowserTests(DashboardBrowserCase):
    async def test_tabs_follow_last_press_and_recover_from_restored_radio(self):
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            await expect(page.locator("[data-post-fields]")).to_be_visible()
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
            tabs = page.get_by_role("tab")
            await expect(tabs).to_have_count(2)
            await expect(tabs.first).to_have_text("Mix description")
            await expect(tabs.first).to_have_attribute("aria-selected", "true")
            await page.get_by_role("tab", name="Discussion").click()
            await expect(page.locator("#dashboard-discussion")).to_be_visible()
            release = asyncio.Event()

            async def slow_library(route):
                # Delay delivery of the panel. Forwarding already-aborted
                # requests on release creates a second, spurious disconnect.
                response = await route.fetch()
                await release.wait()
                await route.fulfill(response=response)

            await page.route(self.url("library"), slow_library)
            try:
                async with page.expect_request(self.url("library")):
                    await library.click()
                await library.click()
                await playing.click()
                await settled("playing")
                await expect(page.locator("#dashboard-discussion")).to_be_visible()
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
            await expect(page.locator("[data-post-fields]")).to_be_visible()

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
                await expect(page.get_by_role("slider", name="Gain for Rain", include_hidden=True)).to_be_visible()
                await expect(page.locator("[data-room-card]")).to_have_attribute("inert", "")
                await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            finally:
                release.set()
            await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            await expect(page.locator("[data-live-mix] [data-core-card]")).to_have_count(1)
            await expect(page.locator("[data-post-fields]")).to_be_visible()

            # A failed controls download still leaves the actual mix and a
            # working link to recover the controls without going to admin.
            await page.route("**/vite/index-*.js", lambda route: route.abort(), times=1)
            await page.reload()
            await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            await expect(page.locator("[data-live-mix] [data-core-card]")).to_be_visible()
            await page.get_by_role("link", name="Reload player controls").click()
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_enabled()
            await expect(page.locator("[data-dashboard-reload]")).to_be_hidden()

    async def check_resting_copy(self, card):
        await expect(card.locator("[data-room-title]")).to_be_visible()
        await expect(card.locator("[data-room-title]")).to_have_text("Sleeping Player")
        await expect(card.locator("[data-sleep-artist]")).to_have_text("Mr. Sleepy Head")
        await expect(card.locator("[data-sleep-status]")).to_have_text("[ Rest ]")
        await expect(card.locator("[data-room-note]")).to_have_text(
            "This room is resting. Wake it up to start a soundscape from its collection."
        )

    async def check_sleep_preview(self, card, diameter):
        marks = card.locator("[data-sleep-header] [data-sleep-mark]")
        await expect(marks).to_have_text(["?"] * self.player.program.algorithm_min_layers)
        await expect(card.locator("[data-sleep-pointer]")).to_have_count(0)
        await self.check_resting_copy(card)
        for selector, size, weight in (("[data-room-title]", "24px", "100"), ("[data-sleep-artist]", "16px", "300")):
            await expect(card.locator(selector)).to_be_visible()
            await expect(card.locator(selector)).to_have_css("font-size", size)
            await expect(card.locator(selector)).to_have_css("font-weight", weight)
        dots = card.locator("[data-sleep-dot]")
        await expect(dots).to_have_count(2)
        self.assertEqual(await dots.evaluate_all("""dots => dots.map(dot => [
            getComputedStyle(dot).width, getComputedStyle(dot, '::after').width
        ])"""), [[diameter, "14px"]] * 2)
        await expect(card.locator("[data-sleep-line]")).to_have_css("height", "8px")

    async def click_wake(self, button, overlay, *, reduced=False):
        await expect(overlay).to_be_hidden()
        # Measure in the browser. Polling for visibility alone can add hundreds
        # of milliseconds to an instant response and mask an early dismissal.
        await overlay.evaluate("""el => {
            const times = window.wakeTimes = [];
            const samples = window.wakeSamples = [];
            const entrances = window.labelEntrances = new Set();
            const root = el.parentElement;
            function sample() {
                const label = root.querySelector('[data-layer-label]');
                if (label) {
                    const visible = getComputedStyle(label).visibility === 'visible';
                    label.getAnimations().forEach(animation => entrances.add(animation));
                    samples.push([performance.now(), visible ? Number(getComputedStyle(label).opacity) : 0,
                        el.hidden ? 0 : Number(getComputedStyle(el).opacity)]);
                }
                if (!el.hidden) requestAnimationFrame(sample);
            }
            const watch = new MutationObserver(() => {
                times.push(performance.now());
                if (el.hidden) watch.disconnect();
                else requestAnimationFrame(sample);
            });
            watch.observe(el, { attributes: true, attributeFilter: ['hidden'] });
        }""")
        await button.click()
        await expect(overlay).to_be_visible()
        await expect(overlay).to_contain_text("Waking up…")
        if reduced:
            self.assertEqual(await overlay.evaluate("el => el.getAnimations({subtree: true}).length"), 0)
        await expect(overlay).to_be_hidden()
        started, finished = await overlay.evaluate("() => window.wakeTimes")
        self.assertGreaterEqual(finished - started, 820 if reduced else 1900)
        if not reduced:
            samples = await overlay.evaluate("() => window.wakeSamples")
            self.assertGreaterEqual(samples[0][0] - started, 240)
            self.assertEqual(await overlay.evaluate("() => window.labelEntrances.size"), 1)
            # A visible final row before the stagger would jump back to zero.
            opacity = [alpha for _, alpha, _ in samples]
            self.assertEqual(opacity[0], 0)
            self.assertEqual(opacity[-1], 1)
            self.assertEqual(opacity, sorted(opacity))
            self.assertTrue(any(0 < alpha < 1 and veil > 0 for _, alpha, veil in samples))
            fade = [time for time, _, veil in samples if .1 < veil < .9]
            self.assertGreater(fade[-1] - fade[0], 400)

    async def test_slow_wake_failure_is_retryable_and_remote_sync_has_no_overlay(self):
        self.player.playing = Prediction.new()
        await self.player.asave(update_fields=["playing"])
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], reduced_motion="reduce")
            remote = await self.open_page(browser, self.sessions[1])
            overlay = page.locator("[data-room-card] [data-wake-overlay]")
            wake = page.locator("[data-action=activate]")
            url = self.url("wake")
            release = asyncio.Event()
            requests = []

            async def unavailable(route):
                requests.append(route.request.method)
                await release.wait()
                await route.fulfill(status=503, json={"error": "Please retry wake."})

            await page.route(url, unavailable)
            try:
                async with page.expect_request(url):
                    await wake.click()
                await expect(overlay).to_be_visible()
                await wake.evaluate("button => button.click()")
                # Even past the full animation budget, a pending request must
                # still own the overlay and block a second activation.
                await asyncio.sleep(1.35)
                await expect(overlay).to_be_visible()
                self.assertEqual(requests, ["POST"])
            finally:
                release.set()
            await expect(page.locator("[data-command-status]")).to_contain_text("Please retry wake.")
            await expect(overlay).to_be_hidden()
            await expect(wake).to_be_enabled()
            await page.unroute(url, unavailable)

            other = remote.locator("[data-room-card] [data-wake-overlay]")
            await other.evaluate("""el => {
                window.wakeCount = 0;
                new MutationObserver(() => {
                    if (!el.hidden) window.wakeCount++;
                }).observe(el, {attributes: true, attributeFilter: ['hidden']});
            }""")
            await self.hold_after(page, "wake", lambda: self.click_wake(wake, overlay, reduced=True))
            for window in (page, remote):
                await expect(window.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            self.assertEqual(await remote.evaluate("window.wakeCount"), 0)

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
            await self.check_sleep_preview(card, "24px")
            overlay = page.locator("[data-room-card] [data-wake-overlay]")
            wake = card.get_by_role("button", name="Wake up")
            await expect(page.locator("[data-transport], [data-share-vote], [data-hold-actions]")).to_have_count(0)
            await expect(wake).to_be_enabled()
            # Measure the actual frame before and after wake. A decorative
            # sleep control should occupy the corresponding live control's slot.
            frame = """card => {
                const origin = card.getBoundingClientRect();
                const box = el => {
                    const rect = el.getBoundingClientRect(), style = getComputedStyle(el);
                    return [rect.x - origin.x, rect.y - origin.y, rect.width, rect.height,
                            style.borderRadius, style.backgroundColor, style.boxShadow];
                };
                const pill = card.querySelector('figure .ring-4');
                return {
                    outer: box(card).slice(0, 5),
                    finish: getComputedStyle(card).backgroundColor,
                    artwork: box(card.querySelector('figure')),
                    heading: box(pill).slice(0, 2),
                    arrows: Array.from(card.querySelectorAll('figure button.scale-x-75'), box),
                    story: box(card.querySelector('.ring-5')),
                    dock: box(card.querySelector('.ring-6')),
                    rail: box(card.querySelector('[role=slider], [data-sleep-line]')).slice(0, 4),
                    circle: box(card.querySelector('[aria-label="Mute this layer"], [data-sleep-dot]')).slice(2, 4)
                };
            }"""
            asleep = await card.locator("[data-core-card]").evaluate(frame)
            self.assertEqual(asleep["circle"], [24, 24])
            self.assertEqual(asleep["heading"][0] - asleep["artwork"][0], 16)
            self.assertEqual(len(asleep["arrows"]), 2)
            await expect(wake).to_have_css("font-size", "18px")
            await overlay.evaluate("""overlay => {
                window.gainFrames = [];
                function record() {
                    const handle = document.querySelector('[data-live-mix] [data-gain-handle]');
                    if (handle && getComputedStyle(handle).visibility === 'visible') {
                        const style = getComputedStyle(handle);
                        const pct = 100 * parseFloat(style.left) / handle.parentElement.clientWidth;
                        window.gainFrames.push([pct, Number(style.opacity)]);
                    }
                    if (!overlay.hidden) requestAnimationFrame(record);
                }
                const watch = new MutationObserver(() => {
                    watch.disconnect();
                    requestAnimationFrame(record);
                });
                watch.observe(overlay, {attributes: true, attributeFilter: ['hidden']});
            }""")
            await card.evaluate("""empty => {
                window.wakeFrames = [];
                const watch = new MutationObserver(() => {
                    if (!empty.inert) return;
                    watch.disconnect();
                    function record() {
                        if (empty.hidden) return;
                        const live = document.querySelector('[data-live-mix]');
                        if (live && live.getBoundingClientRect().top === empty.getBoundingClientRect().top) {
                            window.wakeFrames.push(Number(getComputedStyle(empty).opacity));
                        }
                        requestAnimationFrame(record);
                    }
                    record();
                });
                watch.observe(empty, {attributes: true, attributeFilter: ['inert']});
            }""")
            await self.hold_after(page, "wake", lambda: self.click_wake(wake, overlay))
            await expect(layer).to_be_visible()
            await expect(card).to_be_hidden()
            await layer.locator("[data-gain-handle]").evaluate("""async handle => {
                await Promise.allSettled(handle.getAnimations().map(animation => animation.finished));
            }""")
            frames = await page.evaluate("window.wakeFrames")
            self.assertTrue(any(.1 < alpha < .9 for alpha in frames), frames)
            self.assertGreater(frames[0], frames[-1])
            awake = await page.locator("[data-live-mix] [data-core-card]").evaluate(frame)
            self.assertEqual(asleep.pop("finish"), "rgb(74, 53, 29)")
            self.assertEqual(awake.pop("finish"), "rgb(31, 63, 35)")
            self.assertEqual(asleep, awake)
            level = await layer.get_attribute("aria-valuenow")
            # The first frames reveal a centered pointer. Only the visual
            # position moves, and the final value belongs to the actual mix.
            samples = await page.evaluate("window.gainFrames")
            self.assertTrue(any(abs(pct - 50) < 0.1 and opacity < 1 for pct, opacity in samples), samples)
            target = float(level)
            if abs(target - 50) > 1:
                low, high = sorted((50, target))
                self.assertTrue(any(low + .1 < pct < high - .1 for pct, _ in samples), samples)
            position = await layer.evaluate("""track =>
                100 * parseFloat(getComputedStyle(track.querySelector('[data-gain-handle]')).left) / track.clientWidth
            """)
            self.assertAlmostEqual(position, target, delta=.1)

            # SYSTEM owns room-wide actions. PLAYING should follow its changes
            # without local audio or another toolbar.
            system = await self.open_page(browser, self.sessions[1], viewport={"width": 390, "height": 844})
            await system.get_by_role("radio", name="SYSTEM").click()
            await expect(system.get_by_role("link", name="Open voting page")).to_have_attribute(
                "href", self.origin + self.vote_path,
            )
            await system.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
            await system.get_by_role("button", name="Copy vote link").click()
            await expect(system.locator("[data-copy-vote]")).to_have_text("Link copied")
            copied = await system.evaluate("navigator.clipboard.readText()")
            self.assertEqual(copied, await system.locator("[data-share-vote] a").get_attribute("href"))
            self.assertNotIn(self.player.token, copied)

            async def press(route, name):
                button = system.locator("[data-transport]").get_by_role("button", name=name, exact=True)
                await self.hold_after(system, route, button.click, system=True)

            await press("mute", "Mute")
            await expect(system.get_by_role("button", name="Unmute", exact=True)).to_be_visible()
            await expect(system.locator("[data-muted-message]")).to_be_visible()
            await page.reload()
            await expect(page.locator("[data-connection]")).to_have_text("Dashboard connected")
            await expect(layer).to_have_attribute("aria-valuenow", level)
            async with page.expect_response(self.url("state")):
                await press("mute", "Unmute")
            await expect(system.locator("[data-muted-message]")).to_be_hidden()
            await self.hold_after(page, "stop", page.get_by_role("button", name="Pause this Cosound").click)
            await expect(card).to_be_hidden()
            await expect(layer).to_have_attribute("aria-valuenow", level)
            await expect(system.locator("[data-room-tracks] button")).to_have_count(1)
            await page.reload()
            await expect(page.locator("[data-connection]")).to_have_text("Dashboard connected")
            await expect(card).to_be_hidden()
            resume = page.get_by_role("button", name="Resume this Cosound")
            await expect(resume).to_have_attribute("aria-pressed", "true")
            vote = await page.context.new_page()
            await vote.goto(self.origin + self.vote_path)
            paused = vote.locator("[data-wake-disabled]")
            await expect(paused).to_be_disabled()
            await expect(paused).to_have_text("Paused")
            await expect(vote.locator("[data-room-note]")).to_contain_text("Only the manager can resume")
            await expect(vote.locator("[data-vote-reaction]")).to_have_count(0)
            await self.hold_after(page, "resume", resume.click)
            await expect(vote.locator("[data-vote-reaction]")).to_have_count(2, timeout=10000)
            await vote.close()
            await expect(layer).to_have_attribute("aria-valuenow", level)
            await expect(system.locator("[data-room-tracks] button")).to_have_count(1)
            await press("sleep", "Sleep")
            await self.check_resting_copy(card)
            await press("off", "Turn off")
            await expect(page.get_by_role("switch")).to_be_checked()
            await self.check_resting_copy(card)
            await self.click_wake(wake, overlay)
            blank = page.get_by_role("button", name="Choose sound from library")
            await expect(blank).to_be_visible()
            await expect(page.get_by_role("switch")).to_be_checked()
            await expect(page.locator("[data-live-mix] .empty-layer-galaxy")).to_be_visible()
            await self.player.arefresh_from_db()
            self.assertTrue(self.player.sleeping)
            self.assertEqual(self.player.control_mode, "operator")
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.locator("[data-system]")).to_be_visible()
            await page.get_by_role("radio", name="PLAYING").click()
            await expect(blank).to_be_visible()
            await page.get_by_role("button", name="Remove current layer").click()
            await expect(card).to_be_visible()
            await self.check_resting_copy(card)
            await expect(page.locator("[data-sound-picker]")).to_be_hidden()
            await wake.click()
            await expect(overlay).to_be_hidden()
            await blank.click()
            await self.hold_after(page, "add", page.locator("[data-add-sound]").first.click)
            await expect(layer).to_be_visible()
            await expect(page.get_by_role("switch")).to_be_checked()
            await expect(page.locator("[data-live-mix] .empty-layer-galaxy")).to_have_count(0)
            for window in (system, page):
                self.assertTrue(await window.evaluate("document.documentElement.scrollWidth <= innerWidth"))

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
                await expect(page.locator("[data-player-name] [data-post-announcer]")).to_have_count(0)
                await expect(page.get_by_role("switch")).to_have_count(1)
                await expect(page.get_by_role("switch", name="Manual control")).not_to_be_checked()
                await expect(page.locator("[data-control-mode]")).to_have_text("Algorithmic control on")
                await expect(page.locator("[data-mode-track]")).to_have_css("background-color", "rgb(134, 81, 220)")
                self.assertTrue(await page.locator("[data-playing]").evaluate("""root => {
                    const bounds = selector => root.querySelector(selector).getBoundingClientRect();
                    const control = bounds('[role=switch]');
                    return bounds('[data-player-name]').bottom <= control.top
                        && control.bottom <= bounds('[data-room-card]').top;
                }"""))

            # Observe the transition at the state change, independent of how
            # long the second session takes to receive its own snapshot.
            await switch.evaluate("""button => {
                const label = button.querySelector('[data-control-mode]');
                window.modeChanges = [];
                new MutationObserver(() => {
                    const [animation] = label.getAnimations();
                    const frames = animation?.effect.getKeyframes();
                    window.modeChanges.push(frames?.map(f => [f.opacity, f.transform]));
                }).observe(label, {childList:true});
            }""")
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
                self.assertEqual(await desktop.evaluate("window.modeChanges"), [])
            finally:
                resume.set()
            await expect(remote).to_be_checked()
            await expect(mobile.locator("[data-control-mode]")).to_have_text("Manual control on")
            await expect(remote.locator("[data-mode-track]")).to_have_css("background-color", "rgb(223, 101, 20)")
            await expect(mobile.locator("[data-hold-actions]")).to_have_count(0)
            self.assertEqual(await remote.evaluate("el => el.getAnimations({ subtree: true }).length"), 0)
            await expect(switch).to_be_enabled()
            await expect(switch).to_be_focused()
            await desktop.keyboard.press("Enter")
            await expect(desktop.locator("[data-command-status]")).to_contain_text(
                "The algorithm may change the mix on its next cycle."
            )
            await expect(remote).not_to_be_checked()
            await expect(switch.locator("[data-mode-track]")).to_have_css("background-color", "rgb(134, 81, 220)")
            changes = await desktop.evaluate("window.modeChanges")
            self.assertEqual(len(changes), 2)
            for frames, offset in zip(changes, ("12px", "-12px")):
                self.assertEqual([float(frame[0]) for frame in frames], [0, 1])
                self.assertIn(offset, frames[0][1])

            await expect(switch).to_be_enabled()
            gain = desktop.get_by_role("slider", name="Gain for Rain")
            await expect(gain).to_be_enabled()
            initial = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            await expect(remote).to_be_checked()
            edited = await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            self.assertGreater(datetime.fromisoformat(edited), datetime.fromisoformat(initial))
            remote_gain = mobile.get_by_role("slider", name="Gain for Rain")
            await expect(remote_gain).to_have_attribute("aria-valuenow", "52")
            await expect(gain).to_be_focused()
            for page in (desktop, mobile):
                await expect(page.locator("[data-control-mode]")).to_have_text("Manual control on")
                await expect(page.get_by_role("switch", name="Manual control")).to_be_checked()
                await page.get_by_role("radio", name="SYSTEM").click()
                await expect(page.locator("[data-hold-actions] time")).to_have_attribute("datetime", edited)
            until = await self.hold_after(
                desktop, "extend", desktop.get_by_role("button", name="Extend").click, system=True,
            )
            self.assertGreater(datetime.fromisoformat(until), datetime.fromisoformat(edited))
            for page in (desktop, mobile):
                timer = page.locator("[data-hold-actions] time")
                await expect(timer).to_have_attribute("datetime", until)
                local = await page.evaluate(
                    "iso => new Date(iso).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'})", until,
                )
                await expect(timer).to_have_text(local)

            await self.hold_after(
                mobile, "return-to-algorithm", mobile.get_by_role("button", name="Return now").tap, system=True,
            )
            await expect(desktop.locator("[data-hold-actions]")).to_be_hidden()
            await desktop.get_by_role("radio", name="PLAYING").click()
            await expect(desktop.locator("[data-control-mode]")).to_have_text("Algorithmic control on")
            await expect(switch).not_to_be_checked()

            # Keep manual clears the deadline without reversing the switch.
            await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            keep = mobile.get_by_role("button", name="Keep manual")
            await expect(keep).to_be_visible()
            async with desktop.expect_response(self.url("state")):
                self.assertIsNone(await self.hold_after(mobile, "algorithm", keep.tap, system=True))
            await expect(mobile.locator("[data-hold-actions]")).to_be_hidden()
            await expect(switch).to_be_checked()
            await mobile.get_by_role("radio", name="PLAYING").tap()
            await expect(remote).to_be_checked()
            await self.hold_after(desktop, "algorithm", switch.click)
            await expect(remote).not_to_be_checked()

            # A timed hold is also manual, so the switch hands control back.
            await self.hold_after(desktop, "gain", lambda: gain.press("ArrowRight"))
            await expect(remote).to_be_checked()
            await self.hold_after(mobile, "algorithm", remote.tap)
            await expect(switch).not_to_be_checked()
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

    async def test_open_vote_follows_room_edits_without_a_vote(self):
        private = await Sound.objects.acreate(
            title="Ocean and plane", flavor="Private notes",
            private_player=self.player, published=False,
            file="sounds/private.wav", art="sound_arts/private.jpg", embeddings=[0] * 5,
        )
        async with self.browser() as browser:
            page = await browser.new_page(viewport={"width": 390, "height": 844})
            page.on("pageerror", lambda error: self.errors.append(str(error)))
            await page.route("**/*", lambda route: (
                route.continue_() if route.request.url.startswith(self.origin + "/") else route.abort()
            ))
            await page.goto(self.origin + self.vote_path)
            card = page.locator("[data-vote-display]")
            await expect(card.locator("figure")).to_contain_text("Rain")
            dislike = card.get_by_role("button", name="Dislike", exact=True)
            await dislike.click()
            # Commit the same state a manual addition writes to the Player.
            self.player.control_mode = "operator"
            self.player.playing.add_layer(private.pk, .6)
            await self.player.asave(update_fields=["control_mode", "playing"])
            await expect(card.locator("figure")).to_contain_text(private.title, timeout=10000)
            await expect(card.locator("[data-vote-layer]")).to_have_count(2)
            await expect(dislike).to_have_attribute("aria-pressed", "true")
            await expect(card).not_to_contain_text(private.flavor)
            await expect(card.locator('img[src*="private.jpg"]')).to_have_count(0)

            # Keep following on the same tab after the first change.
            replacement = Prediction.new()
            replacement.add_layer(self.player.playing.layers[0].sound_id, .8)
            self.player.playing = replacement
            await self.player.asave(update_fields=["playing"])
            await expect(card.locator("figure")).to_contain_text("Rain", timeout=10000)
            await expect(card.locator("[data-vote-layer]")).to_have_count(1)
            await expect(dislike).to_have_attribute("aria-pressed", "true")
            self.assertFalse(await Vote.objects.aexists())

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
            status = page.locator("[data-receiver-details]")
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(status).to_contain_text("Confirmed on 1 of 1 receiver")
            await page.get_by_role("radio", name="PLAYING").click()
            dock = page.locator("[data-live-mix] #library-master button")
            await expect(dock).to_have_count(3)
            for index, label in enumerate(("Lower all Sounds", "Pause this Cosound", "Raise all Sounds")):
                await expect(dock.nth(index)).to_have_attribute("aria-label", label)
            await expect(page.locator(
                "[data-save-dialog], [data-current-track-status], [data-receiver-details]"
            )).to_have_count(0)
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

            # The square artwork must shrink with the deck, or its bottom
            # and right controls get clipped on phones.
            figure = page.locator("[data-live-mix] figure")
            await expect(figure).to_be_visible()
            self.assertTrue(await figure.evaluate("""el => {
                const bounds = el.getBoundingClientRect();
                const carousel = el.querySelector('.carousel').getBoundingClientRect();
                return carousel.width <= bounds.width && carousel.height <= bounds.height;
            }"""))
            # PLAYING keeps no favourites, and a public sound takes no edits.
            await expect(page.locator("[data-live-mix]").get_by_role("button", name="Add to favourite sounds")).to_have_count(0)
            await expect(page.locator("[data-live-mix] [data-room-action]")).to_have_count(0)
            await page.get_by_role("button", name="Add a layer").click()
            await expect(page.locator("[data-sound-picker]")).to_be_hidden()
            await page.get_by_role("button", name="Choose sound from library").click()
            picker = page.locator("[data-sound-picker]")
            search = picker.get_by_role("searchbox")
            choice = picker.locator(f'[data-add-sound="{private.pk}"]')
            await search.fill("missing")
            await expect(choice).to_be_hidden()
            await search.fill("FORe")
            await expect(choice).to_contain_text(private.title)
            await self.hold_after(page, "add", choice.click)
            await expect(picker).to_be_hidden()

            # Remount over HTMX. SYSTEM reports the new revision and any
            # failed layers together, independent of the selected card.
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(status).to_contain_text("Rain · Scheduled · 1 pending")
            await expect(status).to_contain_text("Forest · Scheduled · 1 failed")
            await expect(status).to_contain_text("Download failed")
            await page.get_by_role("radio", name="PLAYING").click()
            await expect(page.get_by_role("slider", name="Gain for Rain")).to_be_visible()
            second = page.get_by_role("button", name="2", exact=True)
            await second.click()
            await expect(page.get_by_text(private.flavor, exact=True)).to_be_visible()
            await expect(page.get_by_text("Player only", exact=True)).to_be_visible()
            await expect(page.get_by_role("button", name="Add to favourite sounds")).to_have_count(0)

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
            await press("gains", "Raise all Sounds")
            await expect(page.get_by_role("slider", name="Gain for Forest")).to_have_attribute("aria-valuenow", "100")
            await press("stop", "Pause this Cosound")
            await expect(page.get_by_role("slider", name="Gain for Forest")).to_be_visible()
            await expect(page.locator("[data-empty-mix]")).to_be_hidden()
            await press("resume", "Resume this Cosound")
            await expect(page.locator("[data-wake-overlay]")).to_be_hidden()
            await expect(second).to_be_visible()
            await self.player.arefresh_from_db()
            self.assertEqual(self.player.playing.layers[1].sound_id, private.pk)
            await second.click()
            await expect(page.get_by_role("slider", name="Gain for Forest")).to_be_visible()
            await press("remove", "Remove current layer")
            await expect(second).to_have_count(0)

    async def test_manual_layers_fill_from_left_and_center_only_at_eight(self):
        sounds = [await Sound.objects.acreate(
            title=f"Loop {i}", file=f"sounds/loop-{i}.wav", duration=20,
            published=True, embeddings=[0] * 5,
        ) for i in range(2, 9)]
        await self.player.program.collection.aadd(*sounds)
        for sound in sounds[:4]:
            self.player.playing.add_layer(sound.pk)
        await self.player.asave(update_fields=["playing"])

        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 375, "height": 812})
            dock = page.locator("[data-layer-dock]")

            async def check(count, manager):
                labels = [str(i) for i in range(1, count + 1)]
                if manager and count < 8:
                    labels.append("+")
                await expect(dock.locator("[data-layer-label]")).to_have_text(labels)
                await page.wait_for_function("""count => {
                    const dock = document.querySelector('[data-layer-dock]');
                    const frame = dock.closest('figure').getBoundingClientRect();
                    const rect = dock.getBoundingClientRect();
                    const offset = count === 8 ? (frame.width - rect.width) / 2 : 16;
                    return Math.abs(rect.left - frame.left - offset) <= 1 && rect.right <= frame.right;
                }""", arg=count)

            await check(5, True)
            for count, sound in enumerate(sounds[4:], start=6):
                await page.get_by_role("button", name="Add a layer").click()
                await page.get_by_role("button", name="Choose sound from library").click()
                choice = page.locator(f'[data-add-sound="{sound.pk}"]')
                await self.hold_after(page, "add", choice.click)
                await check(count, True)
            await page.goto(self.origin + self.vote_path)
            await check(8, False)
            await page.set_viewport_size({"width": 1280, "height": 860})
            await check(8, False)
            await self.player.arefresh_from_db()
            self.player.playing.layers.pop()
            await self.player.asave(update_fields=["playing"])
            await page.reload()
            await check(7, False)

    async def test_vote_manual_sleep_respects_manager_control_even_on_a_stale_page(self):
        original = self.player.playing
        self.player.playing = Prediction.new()
        await self.player.asave(update_fields=["playing"])
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], reduced_motion="reduce")
            await page.goto(self.origin + self.vote_path)
            display = page.locator("[data-vote-display]")
            wake = display.locator("[data-activation-authenticated]")
            await expect(wake).to_be_enabled()

            # The manager takes control after the listener already opened Vote.
            self.player.control_mode = "operator"
            await self.player.asave(update_fields=["control_mode"])
            await wake.click()
            disabled = display.locator("[data-wake-disabled]")
            await expect(disabled).to_be_disabled()
            await expect(disabled).to_have_text("Paused")
            await expect(display.locator("[data-room-title]")).to_have_text("Sleeping Player")
            await expect(display.locator("[data-room-note]")).to_contain_text("Only the manager")
            await expect(display.locator("[data-nfc-vote]")).to_have_count(0)
            await self.player.arefresh_from_db()
            self.assertTrue(self.player.sleeping)
            self.assertFalse(await Vote.objects.aexists())

            # An anonymous visitor sees the same restriction. When the manager
            # resumes, the live layers return without another tap or a login.
            await page.context.clear_cookies()
            await page.reload()
            await expect(disabled).to_be_disabled()
            await expect(display.locator("dialog")).to_have_count(0)
            # A transient card-render failure must not strand the listener
            # on Paused after the room has resumed.
            card_url = self.origin + reverse("vote:card") + "**"
            await page.route(card_url, lambda route: route.fulfill(status=503), times=1)
            self.player.playing = original
            async with page.expect_response(card_url, timeout=8000) as first:
                await self.player.asave(update_fields=["playing"])
            self.assertEqual((await first.value).status, 503)
            await expect(disabled).to_be_disabled()
            await expect(display.locator("figure")).to_contain_text("Rain", timeout=10000)
            await expect(display.locator("[data-vote-reaction]")).to_have_count(2)
            await expect(disabled).to_have_count(0)
            self.assertFalse(await Vote.objects.aexists())

    async def test_vote_sign_in_only_shows_the_veil_on_the_resumed_wake_request(self):
        self.player.program.baseline_id = self.player.playing.layers[0].sound_id
        await self.player.program.asave(update_fields=["baseline"])
        self.player.playing = Prediction.new()
        await self.player.asave(update_fields=["playing"])
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            await page.context.clear_cookies()
            await page.goto(self.origin + self.vote_path)
            display = page.locator("[data-vote-display]")
            overlay = display.locator("[data-wake-overlay]")
            await display.locator("#activation-options-button").click()
            await display.locator("[data-activation-auth]").click()
            login = page.locator("#core_modal #anonymous_login_button")
            await expect(login).to_be_visible()
            await expect(overlay).to_be_hidden()
            # The login modal replays the original sign-in button on success.
            await self.click_wake(login, overlay)
            await expect(display.locator("figure")).to_contain_text("Rain")
            self.assertFalse(await Vote.objects.aexists())

    async def test_sleeping_card_on_vote_keeps_both_guest_paths_and_signed_in_action(self):
        forest = await Sound.objects.acreate(
            title="Night forest", flavor="Owls calling", file="sounds/forest.wav",
            published=True, embeddings=[0] * 5,
        )
        self.player.program.algorithm_min_layers = 3
        self.player.program.baseline_id = self.player.playing.layers[0].sound_id
        await self.player.program.asave(update_fields=["algorithm_min_layers", "baseline"])
        self.player.playing = Prediction.new()
        await self.player.asave(update_fields=["playing"])
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 390, "height": 844},
                                        reduced_motion="reduce")
            await self.check_sleep_preview(page.locator("[data-empty-mix]"), "24px")
            await expect(page.locator("[data-post-fields]")).to_be_visible()
            player_width = await page.locator("[data-sleep-card] figure").evaluate("el => el.clientWidth")
            submit = self.origin + reverse("vote:submit_vote")
            layers = self.origin + reverse("vote:layers") + "**"
            payloads = []

            def record_submit(request):
                if request.method == "POST" and request.url.startswith(submit):
                    payloads.append(request.post_data)

            page.on("request", record_submit)
            await page.goto(self.origin + self.vote_path)
            card = page.locator("[data-player-activation-card]")
            await expect(card.locator("[data-sleep-indicator]")).to_be_visible()
            await expect(card.locator("figure button:disabled[inert]")).to_have_count(2)
            await expect(card.locator("figure button:enabled")).to_have_count(0)
            await self.check_sleep_preview(card, "28px")
            display = page.locator("[data-vote-display]")
            overlay = display.locator("[data-wake-overlay]")
            self.assertEqual(await card.locator("[data-sleep-header]").evaluate(
                "el => el.getBoundingClientRect().left - el.closest('figure').getBoundingClientRect().left"
            ), 16)
            self.assertEqual(await card.locator("figure").evaluate("el => el.clientWidth"), player_width)

            async def vote_after_wake():
                deck = display.locator("#deck")
                await expect(card).to_have_count(0)
                await expect(display).not_to_contain_text("Space activated")
                await expect(deck.locator("[data-core-card]")).to_have_count(1)
                await expect(deck.locator("[data-core-card]")).to_have_css("background-color", "rgb(31, 63, 35)")
                await expect(deck.locator("[data-vote-layer]")).to_have_count(1)
                await expect(deck.locator("figure")).to_contain_text("Rain")
                await expect(deck.locator("[data-vote-reaction]")).to_have_count(2)
                dislike = deck.get_by_role("button", name="Dislike", exact=True)
                await dislike.click()
                await expect(dislike).to_have_attribute("aria-pressed", "true")

                # The first read still has the old mix. Change the room after
                # that response and let the next read find the extra sound.
                cooldown = deck.locator("[data-vote-cooldown]")
                async with page.expect_response(layers) as refresh:
                    await deck.get_by_role("button", name="Submit Vote").click()
                response = await refresh.value
                self.assertEqual(response.request.method, "GET")
                self.assertEqual(len((await response.json())["layers"]), 1)
                await expect(cooldown).to_be_visible()
                await expect(deck.locator("figure")).to_contain_text("Rain")
                await self.player.arefresh_from_db()
                self.player.playing.add_layer(forest.pk, .6)
                await self.player.asave(update_fields=["playing"])
                await expect(deck.locator("figure")).to_contain_text("Night forest", timeout=10000)
                await expect(deck.locator("#vote-card-header button")).to_have_count(2)
                await expect(deck.locator("#vote-card-header button").last).to_have_attribute("aria-pressed", "true")
                await expect(deck.locator("#vote-card-body")).to_contain_text("Owls calling")
                await expect(cooldown).to_be_visible()
                await expect(dislike).to_be_disabled()
                await expect(deck.locator("[data-submit-vote]")).to_be_hidden()
                self.assertIn("pleasant=0", payloads[-1])

            await page.emulate_media(reduced_motion="no-preference")
            await self.click_wake(card.locator("[data-activation-authenticated]"), overlay)
            self.assertIn("activation=1", payloads[-1])
            self.assertNotIn("anonymous=", payloads[-1])
            await vote_after_wake()
            await self.player.arefresh_from_db()
            self.assertFalse(self.player.sleeping)
            self.player.playing = Prediction.new()
            await self.player.asave(update_fields=["playing"])
            await page.emulate_media(reduced_motion="reduce")
            await page.context.clear_cookies()
            await page.reload()
            await card.locator("#activation-options-button").click()
            dialog = card.get_by_role("dialog")
            await expect(dialog.locator("[data-activation-auth]")).to_be_visible()
            await expect(overlay).to_be_hidden()
            self.assertEqual(len(payloads), 2)
            await self.click_wake(dialog.locator("[data-activation-anonymous]"), overlay, reduced=True)
            await expect(dialog).to_be_hidden()
            self.assertIn("anonymous=1", payloads[-1])
            await vote_after_wake()
            self.assertEqual(len(payloads), 4)
            self.assertEqual(await Vote.objects.filter(player=self.player, pleasant=0).acount(), 2)
