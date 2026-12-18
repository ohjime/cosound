"""Opt-in Playwright smoke. See README.md for the local test command."""

import asyncio
import os
import re
import socket
from contextlib import asynccontextmanager
from contextvars import Context
from unittest.mock import patch

import uvicorn
from django.conf import settings
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django_tasks.backends.database.models import DBTaskResult
from django_vite.core.asset_loader import DjangoViteAssetLoader
from playwright.async_api import async_playwright, expect

from config.asgi import application
from core.models import Manager, Player, User


@asynccontextmanager
async def local_server():
    # Serve both the built assets and the real session-authenticated socket.
    config = uvicorn.Config(ASGIStaticFilesHandler(application), lifespan="off", log_config=None, access_log=False)
    server = uvicorn.Server(config)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        # A real server does not inherit the Django test method's sync
        # executor. Sharing it can attach cancelled requests to another
        # test's event loop when Chromium navigates away during a read.
        task = asyncio.create_task(server.serve(sockets=[listener]), context=Context())
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task


@override_settings(
    DEBUG=True,
    ALLOWED_HOSTS=["127.0.0.1"],
    OPERATOR_DASHBOARD_ENABLED=True,
    DJANGO_VITE={"default": {**settings.DJANGO_VITE["default"], "dev_mode": False}},
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ManagerGateBrowserTests(TransactionTestCase):
    async def test_sign_in(self):
        # The test runner may have already cached the dev-server asset loader.
        self.enterContext(patch.object(DjangoViteAssetLoader, "_instance", None))
        async with local_server() as self.live_server_url, async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"),
            )
            for javascript in (True, False):
                with self.subTest(javascript=javascript):
                    context = await browser.new_context(
                        java_script_enabled=javascript, viewport={"width": 375, "height": 760},
                    )
                    await context.route("**/*", lambda route: (
                        route.continue_() if route.request.url.startswith(self.live_server_url + "/")
                        else route.abort()
                    ))
                    try:
                        await self._sign_in(await context.new_page(), javascript)
                    finally:
                        await context.close()
            await browser.close()

    async def _sign_in(self, page, javascript):
        user = await User.objects.acreate(username=f"owner{javascript}", email=f"owner{javascript}@example.org")
        manager = await Manager.objects.acreate(name="Venue", user=user)
        player = await Player.objects.acreate(name="Hall", manager=manager)
        url = self.live_server_url + reverse("dashboard:player", args=[player.pk])
        await page.goto(url)
        await page.get_by_label("Email address").fill("nobody@example.org")
        await page.get_by_role("button", name="Send code").click()
        await expect(page.get_by_text("If that email manages this player", exact=False)).to_be_visible()
        self.assertFalse(await DBTaskResult.objects.filter(args_kwargs__kwargs__to_email="nobody@example.org").aexists())
        await page.get_by_role("link", name="Use a different email").click()
        await page.get_by_label("Email address").fill(user.email.upper())
        async with page.expect_response(lambda r: r.request.method == "POST") as sending:
            await page.get_by_role("button", name="Send code").click()
        self.assertEqual((await sending.value).request.headers.get("hx-request"), "true" if javascript else None)
        code_input = page.get_by_label("6-digit verification code")
        await expect(code_input).to_be_visible()
        job = await DBTaskResult.objects.aget(
            task_path="core.tasks.send_auth_email_task", args_kwargs__kwargs__to_email=user.email,
        )
        code = re.search(r"\b[0-9]{6}\b", job.args_kwargs["kwargs"]["body"])
        self.assertIsNotNone(code)
        await code_input.fill(f"{(int(code.group()) + 1) % 1_000_000:06d}")
        await page.get_by_role("button", name="Verify").click()
        await expect(page.get_by_role("alert")).to_contain_text("Invalid code.")
        await code_input.fill(code.group())
        async with page.expect_response(lambda r: r.request.method == "POST") as verifying:
            await page.get_by_role("button", name="Verify").click()
        self.assertEqual((await verifying.value).status, 200 if javascript else 302)
        await expect(page.locator("[data-player-name]")).to_have_text(player.name)
        await expect(page).to_have_url(url)
        if javascript:
            await expect(page.locator("#page-loader")).to_be_hidden()
            await expect(page.locator("[data-connection]")).to_have_text("Dashboard connected")
        state = await page.request.get(self.live_server_url + reverse("dashboard:state", args=[player.pk]))
        self.assertEqual(state.status, 200)
        self.assertEqual((await state.json())["player"]["id"], player.pk)
