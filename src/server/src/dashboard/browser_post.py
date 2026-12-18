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
            article = editor.locator("[data-post-content]")
            tools = editor.locator("[data-post-tools]")
            await expect(article).to_have_text("A quiet morning.")
            await expect(content).to_have_count(0)
            await expect(tools).to_be_hidden()
            await expect(editor.locator("[data-post-author-add]")).to_be_hidden()

            await article.locator("p").click()
            await expect(content).to_be_focused()
            await expect(tools).to_be_visible()
            await expect(tools.locator("header h2")).to_have_text("Mix description")
            await expect(save).to_be_disabled()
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
            await editor.get_by_role("button", name="Add new contributor / author").click()
            author = editor.locator("[data-author-dialog]")
            await expect(author).to_be_visible()
            credit = {"name": "Morgan Lee", "role": "Field recording", "url": "https://example.org/forest"}
            for key, value in credit.items():
                await author.locator(f"input[name={key}]").fill(value)
            await author.get_by_role("button", name="Apply").click()
            await expect(author).to_be_hidden()
            await expect(editor.get_by_role("button", name="Edit contributor Morgan Lee")).to_be_visible()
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
            await expect(tools).to_be_hidden()
            await expect(editor.locator("[data-post-author-edit]")).to_be_hidden()
            await expect(article.locator("strong")).to_have_text("Listen for rain.")
            post = await Post.objects.aget(pk=post_id)
            self.assertEqual((post.title, post.title_size), ("Rain in the hall", 48))
            self.assertEqual((post.font_family, post.article_font_size), ("newsreader", 24))
            self.assertTrue(post.vote_hide_playing)
            self.assertEqual(post.authors, [credit])
            self.assertIn("**Listen for rain.**", post.article)
            await self.player.arefresh_from_db()
            self.assertEqual(self.player.playback_sync["revision"], playback_revision)

            await page.reload()
            await expect(article.locator("strong")).to_have_text("Listen for rain.")
            await expect(tools).to_be_hidden()
            await editor.get_by_role("button", name="Edit mix description").click()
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
            table_body = editor.locator("[data-post-content] table")
            await expect(table_body).to_contain_text("Rain")
            await expect(source).to_be_hidden()
            await table_body.get_by_text("Rain").click()
            await expect(source).to_be_visible()
            await editor.locator("[name=article_font_size]").fill("26")
            await editor.locator("[data-post-save]").click()
            await expect(editor.locator("[data-post-status]")).to_have_text("Saved")
            self.assertEqual((await Post.objects.aget(pk=post_id)).article, table)
            await expect(source).to_be_hidden()
            await editor.locator("[data-post-edit]").click()
            await source.fill("A **new** draft")
            await expect(editor.locator("[data-post-content] strong")).to_have_text("new")
            await Post.objects.filter(pk=post_id).aupdate(article="Another manager session")
            await editor.locator("[data-post-save]").click()
            await expect(editor.locator("[data-post-error]")).to_contain_text("post changed")
            await expect(source).to_have_value("A **new** draft")
            self.assertEqual((await Post.objects.aget(pk=post_id)).article, "Another manager session")

    async def test_empty_description_and_one_contributor_at_a_time(self):
        post_id = self.player.program.post_id
        credits = [{"name": "Taylor", "role": "Writer"}, {"name": "Casey", "role": "Artist"}]
        await Post.objects.filter(pk=post_id).aupdate(article="", authors=credits)
        async with self.browser() as browser:
            page = await self.open_page(browser, self.sessions[0], reduced_motion="reduce")
            editor = page.locator("[data-post-editor]")
            add = editor.locator("[data-post-author-add]")
            pencil = editor.locator("[data-post-author-edit]")
            save = editor.locator("[data-post-save]")
            close = editor.locator("[data-post-close]")
            dialog = editor.locator("[data-author-dialog]")
            name = dialog.locator("input[name=name]")
            rows = editor.locator("[data-post-author]")
            edit = editor.get_by_role("button", name="Add a mix description")
            await expect(rows).to_have_count(2)
            await expect(pencil.first).to_be_hidden()
            await edit.press("Enter")
            await expect(editor.locator(".ProseMirror")).to_be_focused()
            await expect(add).to_be_visible()
            await pencil.first.click()
            await expect(name).to_have_value("Taylor")
            await expect(dialog.locator("input[name=role]")).to_have_value("Writer")
            await name.fill("Uncommitted")
            await dialog.locator("[data-down]").click()
            await dialog.get_by_role("button", name="Cancel").click()
            await expect(rows.first).to_contain_text("Taylor")
            await expect(save).to_be_disabled()

            await add.click()
            await expect(name).to_have_value("")
            await expect(dialog.locator("input[name=role]")).to_have_value("")
            await name.fill("Temporary")
            await page.keyboard.press("Escape")
            await expect(dialog).to_be_hidden()
            await expect(rows).to_have_count(2)
            await expect(save).to_be_disabled()
            await close.click()
            await expect(add).to_be_hidden()

            await edit.click()
            await pencil.last.click()
            await name.fill("Casey Green")
            await dialog.locator("[data-up]").click()
            await dialog.get_by_role("button", name="Apply").click()
            await expect(rows.first).to_contain_text("Casey Green")
            await pencil.last.click()
            await dialog.get_by_role("button", name="Remove").click()
            await expect(rows).to_have_count(1)
            await expect(save).to_be_enabled()
            page.once("dialog", lambda prompt: prompt.dismiss())
            await close.click()
            await expect(save).to_be_enabled()
            page.once("dialog", lambda prompt: prompt.accept())
            await close.click()
            await expect(rows).to_have_count(2)
            await expect(rows.first).to_contain_text("Taylor")
            await expect(rows.last).to_contain_text("Casey · Artist")
            await expect(pencil.first).to_be_hidden()
            await page.get_by_role("radio", name="SYSTEM").click()
            await expect(page.locator("[data-system]")).to_be_visible()
            self.assertEqual((await Post.objects.aget(pk=post_id)).authors, credits)
