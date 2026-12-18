from unittest.mock import patch

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage
from django.test import SimpleTestCase, override_settings
from django.utils.module_loading import import_string
from django_vite.core.asset_loader import DjangoViteConfig

from .vite import ViteWhiteNoiseMiddleware


@override_settings(STATIC_URL="/static/", STATIC_ROOT=None, WHITENOISE_USE_FINDERS=False)
class ViteAssetTests(SimpleTestCase):
    def test_only_vite_scripts_bypass_django_fingerprinting(self):
        config = DjangoViteConfig(**{**settings.DJANGO_VITE["default"], "dev_mode": False})
        client = import_string(config.app_client_class)(config)
        with patch.object(staticfiles_storage, "url", return_value="/static/fingerprinted") as url:
            for name in ("vite/main-Ab_12-xy.js", "vite/index-12345678.mjs"):
                self.assertEqual(client.get_production_server_url(name), "/static/" + name)
            url.assert_not_called()
            for name in ("vite/main-12345678.css", "admin/js/core.js"):
                self.assertEqual(client.get_production_server_url(name), "/static/fingerprinted")
                url.assert_called_with(name)

    def test_cache_versioned_scripts_and_keep_django_cache_detection(self):
        middleware = ViteWhiteNoiseMiddleware()
        for name in ("vite/main-Ab_12-xy.js", "vite/index-12345678.mjs"):
            self.assertTrue(middleware.immutable_file_test("", "/static/" + name))
        for name in ("vite/main.js", "other/main-12345678.js", "vite/main-12345678.css"):
            self.assertFalse(middleware.immutable_file_test("", "/static/" + name))
        admin = "/static/admin/js/core.7e257fdf56dc.js"
        with patch.object(middleware, "get_static_url", return_value=admin) as url:
            self.assertTrue(middleware.immutable_file_test("", admin))
            url.assert_called_once_with("admin/js/core.js")
