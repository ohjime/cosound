from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase, override_settings
from urllib3 import HTTPResponse

from . import providers, transport
from .licenses import allowed_licenses, license_details
from .transport import ProviderError


SOUND = {
    "id": 123, "name": "Bells", "url": "https://freesound.org/s/123/",
    "license": "http://creativecommons.org/licenses/by/3.0/",
    "username": "Bell maker", "duration": 3.2, "filesize": 1024,
    "previews": {"preview-hq-mp3": "https://cdn.freesound.org/previews/123.mp3"},
}
IMAGE = {
    "id": "a9d241eb-1372-42d4-9a19-713eac03fe7b", "title": "Bell tower",
    "url": "https://images.example.org/full.jpg",
    "foreign_landing_url": "https://example.org/tower",
    "creator": "Camera", "license": "cc0", "attribution": "Bell tower by Camera",
    "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
}


@override_settings(FREESOUND_ALLOW_NONCOMMERCIAL=False, OPENVERSE_ALLOW_SHAREALIKE=False)
class LicenseTests(SimpleTestCase):
    def test_default_licenses_and_explicit_opt_ins(self):
        self.assertCountEqual(allowed_licenses("freesound"), ["cc0", "by"])
        self.assertCountEqual(allowed_licenses("openverse"), ["cc0", "pdm", "by"])
        with self.settings(OPENVERSE_ALLOW_SHAREALIKE=True):
            self.assertIn("by-sa", allowed_licenses("openverse"))
            self.assertNotIn("by-nc-sa", allowed_licenses("openverse"))
        with self.settings(FREESOUND_ALLOW_NONCOMMERCIAL=True):
            self.assertCountEqual(allowed_licenses("freesound"), ["cc0", "by", "by-nc"])
            self.assertCountEqual(allowed_licenses("openverse"), ["cc0", "pdm", "by", "by-nc"])
            with self.settings(OPENVERSE_ALLOW_SHAREALIKE=True):
                self.assertIn("by-nc-sa", allowed_licenses("openverse"))
                self.assertNotIn("by-sa", allowed_licenses("freesound"))

    def test_verify_deed_and_code_together(self):
        for version in ("1.0", "2.0", "2.5", "3.0", "4.0"):
            url = f"http://creativecommons.org/licenses/by/{version}/"
            self.assertEqual(license_details("freesound", {"license": url}), ("by", "https" + url[4:]))
        pdm = {"license": "pdm", "license_url": "https://creativecommons.org/publicdomain/mark/1.0/"}
        self.assertEqual(license_details("openverse", pdm)[0], "pdm")
        self.assertIsNone(license_details("openverse", dict(pdm, license="cc0")))
        for url in (
            "https://creativecommons.org/licenses/sampling+/1.0/",
            "https://creativecommons.org/licenses/by-nd/4.0/",
            "https://creativecommons.org/licenses/by-nc-nd/4.0/",
            "https://creativecommons.org/licenses/by-nc/3.0/",
            "https://creativecommons.org.evil.test/licenses/by/4.0/",
            "https://creativecommons.org/licenses/cc0/4.0/",
            "unknown", None,
        ):
            with self.subTest(url=url):
                self.assertIsNone(license_details("freesound", {"license": url}))


@override_settings(
    FREESOUND_ENABLED=True, OPENVERSE_ENABLED=True, FREESOUND_CLIENT_SECRET="mock-api-key",
    OPENVERSE_CLIENT_ID="", OPENVERSE_CLIENT_SECRET="", SOUND_MAX_SECONDS=20,
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}},
)
class ProviderTests(SimpleTestCase):
    def setUp(self):
        self.json = self.enterContext(patch("media_search.providers.get_json"))
        self.download = self.enterContext(patch("media_search.providers.download_to"))
        self.token = self.enterContext(patch("media_search.oauth.access_token", return_value="mock-bearer"))

    def test_search_is_independent_of_oauth_and_filters_again_locally(self):
        self.json.return_value = {"results": [
            SOUND, dict(SOUND, duration=15), dict(SOUND, license="unknown"), {"id": 1},
        ]}
        items = providers.search("freesound", "bells", license="by", min_duration=1, max_duration=8)
        self.assertEqual([item["id"] for item in items], ["123"])
        self.assertEqual(items[0]["preview_url"], SOUND["previews"]["preview-hq-mp3"])
        url, header = self.json.call_args.args
        self.assertEqual(header, "Token mock-api-key")
        self.assertNotIn("mock-api-key", url + str(items))
        filters = parse_qs(urlsplit(url).query)["filter"][0]
        self.assertIn("duration:[1 TO 8]", filters)
        self.assertIn('"Attribution"', filters)
        self.token.assert_not_called()

    def test_import_rechecks_the_actual_record_before_download(self):
        for fields in (
            {"license": "https://creativecommons.org/licenses/by-nd/4.0/"},
            {"duration": 20.1}, {"filesize": 51 * 1024**2}, {"id": 321},
        ):
            self.json.return_value = dict(SOUND, **fields)
            with self.subTest(fields=fields), self.assertRaises(ProviderError):
                with providers.import_media("freesound", "123"):
                    self.fail()
        self.assertEqual(self.json.call_count, 4)
        self.token.assert_not_called()
        self.download.assert_not_called()

    def test_original_download_and_attribution(self):
        self.json.return_value = SOUND
        with providers.import_media("freesound", "123") as (upload, credit):
            self.assertFalse(upload.closed)
            self.assertEqual(credit["provider"], "freesound")
            self.assertEqual(credit["license"], "by")
            self.assertIn("Bell maker", credit["attribution"])
            self.assertNotIn("mock-bearer", str(credit))
            self.download.assert_called_once_with(
                upload, "https://freesound.org/apiv2/sounds/123/download/", "Bearer mock-bearer", 50 * 1024**2,
            )
        self.assertTrue(upload.closed)

    def test_openverse_uses_optional_credentials_only_on_the_api(self):
        self.json.return_value = {"results": [IMAGE]}
        self.assertEqual(providers.search("openverse", "tower")[0]["creator"], "Camera")
        self.assertEqual(self.json.call_args.args[1], "")
        with self.settings(OPENVERSE_CLIENT_ID="mock-id", OPENVERSE_CLIENT_SECRET="mock-secret"):
            self.json.side_effect = [
                {"access_token": "mock-openverse", "expires_in": 3600}, {"results": [IMAGE]}, IMAGE,
            ]
            providers.search("openverse", "tower")
            with providers.import_media("openverse", IMAGE["id"]) as (upload, credit):
                self.assertEqual(credit["attribution"], IMAGE["attribution"])
                self.assertEqual(credit["source_url"], IMAGE["foreign_landing_url"])
                self.assertEqual(self.json.call_args.args[1], "Bearer mock-openverse")
                self.download.assert_called_once_with(upload, IMAGE["url"], "", 10 * 1024**2)

    def test_artwork_relay_fetches_only_the_openverse_thumbnail(self):
        image = self.enterContext(patch("media_search.providers.get_image", return_value=(b"webp", "image/webp")))
        self.assertEqual(providers.artwork_thumbnail(IMAGE["id"]), (b"webp", "image/webp"))
        image.assert_called_once_with(
            providers.OPENVERSE_API + f"images/{IMAGE['id']}/thumb/", "",
            providers.THUMBNAIL_MAX_BYTES, providers.THUMBNAIL_TYPES,
        )
        with self.assertRaisesRegex(ProviderError, "valid"):
            providers.artwork_thumbnail("../../private/")
        with self.settings(OPENVERSE_ENABLED=False), self.assertRaisesRegex(ProviderError, "disabled"):
            providers.artwork_thumbnail(IMAGE["id"])
        image.assert_called_once()

    def test_invalid_credentials_and_ids_fail_before_http(self):
        with self.settings(FREESOUND_CLIENT_SECRET=""), self.assertRaisesRegex(ProviderError, "API key"):
            providers.search("freesound", "bells")
        for provider in ("openverse", "freesound"):
            with self.assertRaises(ProviderError), providers.import_media(provider, "../private/"):
                self.fail()
        self.json.assert_not_called()


class TransportTests(SimpleTestCase):
    def setUp(self):
        self.address = self.enterContext(patch("media_search.transport.socket.getaddrinfo"))
        self.address.return_value = [(2, 1, 6, "", ("8.8.8.8", 443))]
        self.open = self.enterContext(patch("media_search.transport.urllib3.HTTPSConnectionPool.urlopen"))

    def response(self, body=b"", status=200, **headers):
        return HTTPResponse(body=BytesIO(body), status=status, headers=headers, preload_content=False)

    def test_quota_outage_timeout_and_invalid_responses_are_safe(self):
        for response, expected in (
            (self.response(status=429), "limit"), (self.response(status=502), "unavailable"),
            (TimeoutError("sensitive"), "timed out"), (self.response(b"invalid"), "unavailable"),
            (self.response(b" " * 524289), "too large"),
        ):
            self.open.side_effect = [response]
            with self.subTest(expected=expected), self.assertRaisesRegex(ProviderError, expected):
                transport.get_json("https://provider.example/test")
        self.assertEqual(self.open.call_count, 5)

    def test_pinned_public_destination_only_and_redirect_strips_bearer(self):
        self.open.side_effect = [
            self.response(status=302, Location="https://cdn.example/asset"), self.response(b"123"),
        ]
        out = BytesIO()
        transport.download_to(out, "https://provider.example/audio", "Bearer mock-token", 3)
        self.assertEqual(out.read(), b"123")
        self.assertEqual(self.open.call_args_list[0].kwargs["headers"]["Authorization"], "Bearer mock-token")
        self.assertNotIn("Authorization", self.open.call_args.kwargs["headers"])
        self.address.return_value = [(2, 1, 6, "", ("127.0.0.1", 443))]
        with self.assertRaisesRegex(ProviderError, "unsafe"):
            transport.download_to(out, "https://provider.example/asset", "", 10)
        self.assertEqual(self.open.call_count, 2)

    def test_original_download_quota_is_explained_without_retries(self):
        self.open.return_value = self.response(status=429)
        with self.assertRaisesRegex(ProviderError, "30 per minute and 500 per day"):
            transport.download_to(BytesIO(), "https://freesound.org/download/", "Bearer mock", 1024)
        self.open.assert_called_once()
        self.assertFalse(self.open.call_args.kwargs["retries"])

    def test_relayed_images_must_declare_a_raster_type(self):
        types = frozenset({"image/png"})
        self.open.return_value = self.response(b"png", **{"Content-Type": "image/png; charset=binary"})
        self.assertEqual(transport.get_image("https://provider.example/thumb/", "", 10, types), (b"png", "image/png"))
        for content_type in ("image/svg+xml", "text/html", None):
            headers = {"Content-Type": content_type} if content_type else {}
            self.open.return_value = self.response(b"<svg/>", **headers)
            with self.subTest(content_type=content_type), self.assertRaisesRegex(ProviderError, "unsupported"):
                transport.get_image("https://provider.example/thumb/", "", 10, types)

    def test_reject_oversize_with_or_without_length_header(self):
        for headers in ({}, {"Content-Length": "10"}):
            self.open.return_value = self.response(b"1234", **headers)
            with self.assertRaisesRegex(ProviderError, "too large"):
                transport.download_to(BytesIO(), "https://provider.example/image", "", 3)
