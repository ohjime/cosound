"""A room manager can edit the shared post from PLAYING on a phone."""

from playwright.async_api import expect

from core.models import Post

from .browser_playing import DashboardBrowserCase


class PostBrowserTests(DashboardBrowserCase):
    async def test_manager_edits_description_and_preserves_draft_until_save(self):
        post_id = self.player.program.post_id
        playback_revision = self.player.playback_sync["revision"]
        await Post.objects.filter(pk=post_id).aupdate(article="A quiet morning.")
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], viewport={"width": 390, "height": 844})
            editor = page.locator("[data-post-editor]")
            content = editor.locator("[data-post-content] .ProseMirror[contenteditable=true]")
            save = editor.locator("[data-post-save]")
            status = editor.locator("[data-post-status]")
            await expect(content).to_have_text("A quiet morning.")
            await expect(save).to_be_disabled()

            await content.click()
            await content.press("Control+a")
            await page.keyboard.type("Listen for rain.")
            await content.press("Control+a")
            await editor.get_by_role("button", name="Bold", exact=True).click()
            await expect(content.locator("strong")).to_have_text("Listen for rain.")
            await editor.get_by_role("button", name="Undo").click()
            await expect(content.locator("strong")).to_have_count(0)
            await editor.get_by_role("button", name="Redo").click()
            await expect(content.locator("strong")).to_have_text("Listen for rain.")

            font = editor.locator("select[name=font_family]")
            size = editor.locator("input[name=article_font_size]")
            await font.select_option("newsreader")
            await size.fill("24")
            await expect(editor.locator("[data-post-content]")).to_have_css("font-size", "24px")
            await editor.locator("[data-post-settings] > summary").click()
            await editor.locator("input[name=title]").fill("Rain in the hall")
            await editor.locator("input[name=title_size]").fill("48")
            await editor.locator("[data-post-vote] > summary").click()
            await editor.locator("[name=vote_hide_playing]").check()
            await expect(editor.locator("[data-preview-heading]")).to_be_hidden()
            await editor.locator("[data-post-author-add]").click()
            author = editor.locator("[data-post-author]").last
            credit = {"name": "Morgan Lee", "role": "Field recording", "url": "https://example.org/forest"}
            for key, value in credit.items():
                await author.locator(f"input[name={key}]").fill(value)
            await expect(status).to_have_text("Unsaved changes")
            await expect(save).to_be_enabled()
            self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

            # Discussion stays in the same panel. A top-level swap would
            # destroy this editor and must let the manager cancel.
            await page.get_by_role("tab", name="Discussion").click()
            await expect(editor).to_be_hidden()
            await page.get_by_role("tab", name="Mix description").click()
            await expect(content.locator("strong")).to_have_text("Listen for rain.")
            prompts = []

            async def cancel(dialog):
                prompts.append(dialog.type)
                await dialog.dismiss()

            page.on("dialog", cancel)
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.get_by_role("radio", name="PLAYING")).to_be_checked()
            page.remove_listener("dialog", cancel)
            self.assertEqual(prompts, ["confirm"])
            await expect(status).to_have_text("Unsaved changes")
            self.assertEqual((await Post.objects.aget(pk=post_id)).article, "A quiet morning.")

            url = self.url("post")
            async with page.expect_response(lambda response: (
                response.url == url and response.request.method == "POST"
                and response.request.post_data_json["action"] == "save"
            )) as saving:
                await save.click()
            self.assertEqual((await saving.value).status, 200)
            await expect(status).to_have_text("Saved")
            await expect(save).to_be_disabled()
            post = await Post.objects.aget(pk=post_id)
            self.assertEqual((post.title, post.title_size), ("Rain in the hall", 48))
            self.assertEqual((post.font_family, post.article_font_size), ("newsreader", 24))
            self.assertTrue(post.vote_hide_playing)
            self.assertEqual(post.authors, [credit])
            self.assertIn("**Listen for rain.**", post.article)
            await self.player.arefresh_from_db()
            self.assertEqual(self.player.playback_sync["revision"], playback_revision)

            await page.reload()
            await expect(content.locator("strong")).to_have_text("Listen for rain.")
            await expect(font).to_have_value("newsreader")
            await expect(size).to_have_value("24")
            await expect(editor.locator("[data-post-credits]")).to_contain_text("Morgan Lee")
            await editor.locator("[data-post-source]").click()
            source = editor.locator("textarea[name=article]")
            await expect(source).to_be_visible()
            await expect(source).to_have_value(post.article)
            await expect(editor.locator("[data-post-content] strong")).to_have_text("Listen for rain.")
            await expect(save).to_be_disabled()

    async def test_table_preview_preserves_markdown_and_stale_drafts(self):
        post_id = self.player.program.post_id
        table = "Layer | Level\r\n--- | ---\r\nRain | 50%\r\n"
        await Post.objects.filter(pk=post_id).aupdate(article=table)
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0])
            editor = page.locator("[data-post-editor]")
            source = editor.locator("textarea[name=article]")
            await expect(source).to_be_visible()
            await expect(editor.locator("[data-post-content] table")).to_contain_text("Rain")
            await editor.locator("[name=article_font_size]").fill("26")
            await editor.locator("[data-post-save]").click()
            await expect(editor.locator("[data-post-status]")).to_have_text("Saved")
            self.assertEqual((await Post.objects.aget(pk=post_id)).article, table)
            await source.fill("A **new** draft")
            await expect(editor.locator("[data-post-content] strong")).to_have_text("new")
            await Post.objects.filter(pk=post_id).aupdate(article="Another manager session")
            await editor.locator("[data-post-save]").click()
            await expect(editor.locator("[data-post-error]")).to_contain_text("post changed")
            await expect(source).to_have_value("A **new** draft")
            self.assertEqual((await Post.objects.aget(pk=post_id)).article, "Another manager session")
