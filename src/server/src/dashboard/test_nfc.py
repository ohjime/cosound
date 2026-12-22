import io
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from core.models import Manager, Player, User
from vote.links import vote_key
from dashboard.nfc_artwork import CARD_SIZE, QR_BOX, qr_image, render_card


@override_settings(OPERATOR_DASHBOARD_ENABLED=True)
class NFCCardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(username="nfc-owner", email="owner@example.org")
        cls.other = User.objects.create_user(username="nfc-other", email="other@example.org")
        cls.player = Player.objects.create(manager=Manager.objects.create(user=cls.owner, name="Manager"), name="Kipnes Hall")
        cls.foreign = Player.objects.create(manager=Manager.objects.create(user=cls.other, name="Other"), name="Other venue")

    def setUp(self):
        self.enterContext(patch("dashboard.views.dashboard_version", return_value=1))
        self.client.force_login(self.owner)

    def url(self, route="nfc", player=None, *args):
        return reverse("dashboard:" + route, args=[(player or self.player).pk, *args])

    def test_tab_uses_signed_room_link_for_preview_and_download(self):
        params = {"section": "Front & desk", "choice": "0"}
        response = self.client.get(self.url(), params)
        self.assertContains(response, 'data-dashboard-tab="nfc"')
        self.assertContains(response, 'Generate card')
        self.assertContains(response, 'Download print PDF')
        self.assertNotContains(response, self.player.token)
        link = response.context["nfc_vote_url"]
        self.assertEqual(urlsplit(link).path, "/vote/")
        self.assertEqual(parse_qs(urlsplit(link).query), {
            "player": [vote_key(self.player)], "section": ["Front & desk"], "choice": ["0"]
        })
        partial = self.client.get(self.url(), params, HTTP_HX_REQUEST="true")
        self.assertContains(partial, 'data-dashboard-tab="nfc"')
        self.assertEqual(partial.context["nfc_vote_url"], link)

    def test_preview_and_download_are_actual_png_or_pdf(self):
        params = {"section": "Lobby", "choice": "1"}
        page = self.client.get(self.url(), params)
        with patch("dashboard.views_nfc.render_card", wraps=render_card) as renderer:
            preview = self.client.get(self.url("nfc-preview"), params)
        self.assertEqual(renderer.call_args.args[0], page.context["nfc_vote_url"])
        self.assertEqual(renderer.call_args.args[1:], ("Kipnes Hall", "Lobby", "1"))
        self.assertEqual(preview["Content-Type"], "image/png")
        self.assertIn("no-store", preview["Cache-Control"])
        with Image.open(io.BytesIO(preview.content)) as image:
            self.assertEqual(image.size, CARD_SIZE)
            self.assertAlmostEqual(image.info["dpi"][0], 300, delta=.2)
            # The QR is on a solid white square, with at least its four-module
            # quiet zone intact. Verify against the same signed link encoding.
            expected = qr_image(page.context["nfc_vote_url"], QR_BOX[2] - QR_BOX[0])
            x = QR_BOX[0] + (QR_BOX[2] - QR_BOX[0] - expected.width) // 2
            y = QR_BOX[1] + (QR_BOX[3] - QR_BOX[1] - expected.height) // 2
            self.assertEqual(image.crop((x, y, x + expected.width, y + expected.height)).tobytes(), expected.tobytes())
        for format, mime, magic in (("png", "image/png", b"\x89PNG"), ("pdf", "application/pdf", b"%PDF"), ("qr", "image/png", b"\x89PNG")):
            download = self.client.get(self.url("nfc-download", None, format), params)
            self.assertEqual(download["Content-Type"], mime)
            self.assertTrue(download["Content-Disposition"].startswith("attachment;"))
            self.assertTrue(download.content.startswith(magic))

    def test_inputs_and_access_are_checked(self):
        for params in ({"section": "x" * 61}, {"choice": "broken"}):
            self.assertContains(self.client.get(self.url(), params), "valid card type")
            self.assertEqual(self.client.get(self.url("nfc-preview"), params).status_code, 400)
        self.assertEqual(self.client.get(self.url("nfc-download", None, "zip")).status_code, 400)
        for route, args in (("nfc", ()), ("nfc-preview", ()), ("nfc-download", ("pdf",))):
            self.assertEqual(self.client.get(self.url(route, self.foreign, *args)).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url("nfc-preview")).status_code, 404)
        with self.settings(OPERATOR_DASHBOARD_ENABLED=False):
            self.client.force_login(self.owner)
            self.assertEqual(self.client.get(self.url()).status_code, 404)
