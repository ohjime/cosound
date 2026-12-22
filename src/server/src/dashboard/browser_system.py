"""Opt-in after npm run build, from src/server/src:
uv run --offline --no-sync --with playwright python main.py test --noinput dashboard.browser_system
"""

from datetime import timedelta
from shutil import which
from unittest.mock import patch
from uuid import uuid4

from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_vite.core.asset_loader import DjangoViteAssetLoader
from playwright.async_api import async_playwright, expect

from core.models import Manager, Player, Prediction, Sound, SpatialRoom, SpatialSpeaker, User
from core.player_mix import player_mix
from receivers.models import Receiver


@override_settings(
    DEBUG=True, OPERATOR_DASHBOARD_ENABLED=True, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
    DJANGO_VITE={"default": {**settings.DJANGO_VITE["default"], "dev_mode": False}},
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
    MEDIA_URL="/media/",
)
class SystemBrowserTests(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def setUp(self):
        # django-vite caches the dev server setting at startup.
        self.enterContext(patch.object(DjangoViteAssetLoader, "_instance", None))
        user = User.objects.create_user(username="operator", email="operator@example.org")
        self.client.force_login(user)
        manager = Manager.objects.create(name="Venue", user=user)
        self.player = Player.objects.create(name="Hall", manager=manager)
        self.sound = Sound.objects.create(title="Rain", published=True, embeddings=[0] * 5)
        mix = Prediction.new()
        mix.add_layer(self.sound.pk, 0.5)
        self.player.update(mix)
        SpatialRoom.objects.create(player=self.player, enabled=True)
        self.receiver = Receiver.provision(player=self.player, name="Front unit")[0]
        self.receiver.instance_id = uuid4()
        self.receiver.save(update_fields=["instance_id"])
        fields = dict(player=self.player, name="North", instance_id=self.receiver.instance_id,
                      x=0.1, y=0.5, last_seen=timezone.now())
        leader = SpatialSpeaker.objects.create(channel=0, **fields)
        SpatialSpeaker.objects.create(channel=1, group_leader=leader, **fields)

    def url(self, route):
        return self.live_server_url + reverse(f"dashboard:{route}", args=[self.player.pk])

    @database_sync_to_async
    def receiver_room(self):
        return player_mix(Player.objects.get(pk=self.player.pk))["spatial_room"]

    async def test_system(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=which("chromium") or which("google-chrome"))
            context = await browser.new_context(reduced_motion="reduce", service_workers="block", has_touch=True)
            await context.route("**/*", lambda route: (
                route.continue_() if route.request.url.startswith(self.live_server_url + "/") else route.abort()
            ))
            # StaticLiveServerTestCase serves HTTP only. Exercise command-driven refreshes.
            await context.route_web_socket("**/*", lambda socket: None)
            cookie = settings.SESSION_COOKIE_NAME
            await context.add_cookies([{
                "name": cookie, "value": self.client.cookies[cookie].value, "url": self.live_server_url,
            }])
            page = await context.new_page()
            await page.clock.install()
            errors = []
            page.on("pageerror", lambda error: errors.append(error))
            page.set_default_timeout(6500)
            await page.goto(self.url("system"))
            await page.locator("#page-loader").wait_for(state="hidden")
            await self.move_group(page)
            # Remount SYSTEM over HTMX before drawing on the same room.
            await page.get_by_role("radio", name="PLAYING").click()
            await expect(page.locator("[data-dashboard-tab=playing]")).to_be_visible()
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.locator("[data-room-speakers] button")).to_contain_text("35% across")
            await self.draw_path(page)
            await self.mobile_controls(page)
            await self.revoke_credential(page)
            self.assertEqual(errors, [])
            await browser.close()

    async def test_delete_offline_receiver_from_system(self):
        await SpatialSpeaker.objects.filter(player=self.player).aupdate(
            last_seen=timezone.now() - timedelta(seconds=120),
        )
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(executable_path=which("chromium") or which("google-chrome"))
            context = await browser.new_context(reduced_motion="reduce", service_workers="block")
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
            page.on("pageerror", lambda error: errors.append(error))
            page.set_default_timeout(6500)
            await page.goto(self.url("system"))
            row = page.locator("[data-room-speakers] button")
            await expect(row).to_contain_text("Stale")
            await row.click()
            remove = page.locator("[data-speaker-dialog]").get_by_role("button", name="Delete offline receiver")
            await remove.click()
            dialog = page.locator("[data-delete-dialog]")
            await expect(dialog).to_contain_text(self.receiver.name)
            await expect(dialog).to_contain_text("permanently revoked")
            await expect(dialog).to_contain_text("Group")
            await dialog.get_by_role("button", name="Cancel").click()
            self.assertTrue(await SpatialSpeaker.objects.filter(player=self.player).aexists())
            await remove.click()
            async with page.expect_response(self.url("system-delete")) as response:
                await dialog.get_by_role("button", name="Delete offline receiver").click()
            self.assertEqual((await response.value).status, 200)
            await expect(dialog).to_be_hidden()
            await expect(row).to_have_count(0)
            await expect(page.locator("[data-room-status]")).to_have_text("Offline receiver deleted.")
            await self.receiver.arefresh_from_db()
            self.assertIsNotNone(self.receiver.revoked_at)
            self.assertEqual(errors, [])
            await browser.close()

    async def save_layout(self, page, action):
        async with page.expect_response(self.url("state")) as refresh:
            async with page.expect_response(
                lambda r: r.url == self.url("system-layout") and r.request.method == "POST"
            ) as response:
                await action()
            self.assertEqual((await response.value).status, 200)
        await (await refresh.value).finished()

    async def move_group(self, page):
        marker = page.locator("[data-room-markers] button[data-kind=speaker]")
        await marker.focus()
        await page.keyboard.down("ArrowDown")
        await expect(page.locator("[data-room-status]")).to_contain_text("51% down")
        await page.keyboard.press("Escape")
        await page.keyboard.up("ArrowDown")
        await self.save_layout(page, lambda: marker.press("ArrowRight"))
        for speaker in (await self.receiver_room())["speakers"]:
            self.assertAlmostEqual(speaker["x"], 0.11)
            self.assertAlmostEqual(speaker["y"], 0.5)
        await expect(page.locator("[data-room-status]")).to_have_text("Speaker position saved.")
        box = await marker.bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        await page.mouse.move(x, y)
        await page.mouse.down()
        await page.mouse.move(x + 90, y - 45, steps=6)
        self.assertEqual((await self.receiver_room())["speakers"][0]["x"], 0.11)
        await self.save_layout(page, page.mouse.up)
        await expect(page.locator("[data-room-status]")).to_have_text("Speaker position saved.")
        for speaker in (await self.receiver_room())["speakers"]:
            self.assertGreater(speaker["x"], 0.3)
            self.assertLess(speaker["y"], 0.41)
        await marker.press("Enter")
        popup = page.locator("[data-speaker-dialog]")
        await popup.locator("[data-x]").fill("35")
        await popup.locator("[data-y]").fill("70")
        await self.save_layout(page, popup.get_by_role("button", name="Save position").click)
        await expect(popup).to_be_hidden()
        speakers = (await self.receiver_room())["speakers"]
        self.assertEqual([(s["x"], s["y"]) for s in speakers], [(0.35, 0.7)] * 2)

    async def draw_path(self, page):
        before = await self.receiver_room()
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        row = page.locator("[data-room-tracks] button")
        await row.press("Enter")
        track = page.locator("[data-track-dialog]")
        draw = track.get_by_role("button", name="Draw path")
        overlay = page.locator("[data-draw-dialog]")
        canvas = overlay.locator("[data-canvas]")
        await draw.press("Enter")
        await expect(track).to_be_hidden()
        await expect(canvas).to_be_focused()
        await canvas.press("Escape")
        await expect(draw).to_be_focused()
        await draw.click()
        await canvas.drag_to(canvas, source_position={"x": 60, "y": 60}, target_position={"x": 160, "y": 135})
        await expect(overlay.locator("[data-save-path]")).to_be_enabled()
        await overlay.get_by_role("button", name="Cancel").click()
        await expect(draw).to_be_focused()
        await draw.click()
        await canvas.press("ArrowRight")
        await canvas.press("Enter")
        await overlay.get_by_role("button", name="Undo").click()
        for x, y in [(60, 60), (180, 60), (120, 180)]:
            await canvas.click(position={"x": x, "y": y})
        await overlay.locator("[data-duration]").fill("7")
        await overlay.get_by_role("button", name="Preview").click()
        await expect(overlay.locator("[data-preview-status]")).to_contain_text("Preview point 1")
        await overlay.get_by_role("button", name="Save path").click()
        await expect(draw).to_be_focused()
        await expect(track).to_contain_text(self.sound.title)
        self.assertEqual(posts, [])
        self.assertEqual(await self.receiver_room(), before)
        await self.save_layout(page, track.get_by_role("button", name="Apply", exact=True).click)
        self.assertEqual(posts, [self.url("system-layout")])
        after = await self.receiver_room()
        self.assertEqual(after["speakers"], before["speakers"])
        layer, = after["tracks"]
        self.assertEqual(layer["sound_id"], self.sound.pk)
        self.assertEqual(layer["behavior"]["mode"], "loop")
        self.assertEqual(layer["behavior"]["seconds"], 7)
        self.assertEqual(len(layer["behavior"]["points"]), 3)
        # Reduced motion holds the computed position until another snapshot,
        # even when the server's two-second lead time has elapsed.
        await expect(row).to_contain_text("Loop")
        marker = page.locator("[data-room-markers] button[data-kind=track]")
        position = await marker.get_attribute("style")
        await page.clock.fast_forward(3500)
        self.assertEqual(await marker.get_attribute("style"), position)
        await page.emulate_media(reduced_motion="no-preference")
        await page.clock.run_for(120)
        await expect(marker).not_to_have_attribute("style", position)
        # Turning the spatial mix back on from the popup should preserve
        # the path and its existing clock, without restarting the lap.
        await self.save_layout(page, page.locator("[data-enabled]").click)
        await expect(page.locator("[data-room-mode]")).to_have_text("Spatial mix off")
        await row.click()
        await track.locator("[data-enable-with-track]").check()
        await self.save_layout(page, track.locator("[data-apply]").click)
        await expect(track).to_be_hidden()
        self.assertEqual((await self.receiver_room())["tracks"], after["tracks"])

    async def mobile_controls(self, page):
        await page.set_viewport_size({"width": 375, "height": 812})
        row = page.locator("[data-room-tracks] button")
        track = page.locator("[data-track-dialog]")
        await row.tap()
        await expect(track.locator("[data-apply]")).to_be_disabled()
        await track.locator("[data-draw]").tap()
        overlay = page.locator("[data-draw-dialog]")
        await expect(overlay.locator("[data-point-count]")).to_contain_text("3 points")
        await overlay.locator("[data-clear]").tap()
        for x, y in [(40, 180), (220, 40)]:
            await overlay.locator("[data-canvas]").tap(position={"x": x, "y": y})
        await overlay.locator("[data-line-mode]").select_option("pingpong")
        await overlay.locator("[data-preview]").tap()
        await expect(overlay.locator("[data-preview-marker]")).to_be_visible()
        await overlay.locator("[data-save-path]").tap()
        await expect(track.locator("[data-draft]")).to_contain_text("Back and forth")
        # Simulate an intervening write from another operator, without a socket.
        current = await SpatialRoom.objects.aget(player=self.player)
        current.revision += 1
        await current.asave(update_fields=["revision"])
        async with page.expect_response(self.url("system-layout")) as response:
            await track.locator("[data-apply]").tap()
        self.assertEqual((await response.value).status, 409)
        await expect(track.locator("[data-message]")).to_contain_text("reopen")
        self.assertEqual((await self.receiver_room())["tracks"][0]["behavior"]["mode"], "loop")
        await track.locator("[data-close]").tap()
        await row.tap()
        await track.locator("[data-mode]").select_option("shuffle")
        await self.save_layout(page, track.locator("[data-apply]").tap)
        await expect(row).to_contain_text("S1 100%")
        await expect(page.locator("[data-room-markers] [data-kind=track]")).to_have_count(0)
        speakers = page.locator("[data-room-speakers] button")
        dialog = page.locator("[data-speaker-dialog]")
        for action, count in [("ungroup", 2), ("switch", 2), ("switch", 2), ("group", 1)]:
            await speakers.first.tap()
            if action == "group":
                await dialog.get_by_role("checkbox").check()
            await dialog.locator(f"[data-{action}]").tap()
            await expect(dialog).to_be_hidden()
            await expect(speakers).to_have_count(count)
        await expect(page.locator("[data-room-markers] [data-kind=speaker]")).to_have_count(1)

    async def revoke_credential(self, page):
        await page.locator("[data-room-speakers] button").click()
        revoke = page.locator("[data-speaker-dialog]").get_by_role("button", name="Revoke")
        await revoke.click()
        confirm = page.locator("[data-revoke-dialog]")
        for detail in [self.receiver.name, self.receiver.token_prefix, "Group", "Ch 1", "Ch 2"]:
            await expect(confirm).to_contain_text(detail)
        await confirm.get_by_role("button", name="Cancel").click()
        await self.receiver.arefresh_from_db()
        self.assertIsNone(self.receiver.revoked_at)
        await revoke.click()
        async with page.expect_response(self.url("system-revoke")) as response:
            await confirm.get_by_role("button", name="Revoke credential").click()
        self.assertEqual((await response.value).status, 200)
        await self.receiver.arefresh_from_db()
        self.assertIsNotNone(self.receiver.revoked_at)
