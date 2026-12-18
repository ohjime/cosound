"""Keep JavaScript module URLs identical in Django HTML and Vite imports."""

import posixpath
import re
from urllib.parse import urljoin

from django.conf import settings
from django_vite.core.asset_loader import DjangoViteAppClient
from whitenoise.middleware import WhiteNoiseMiddleware


class ViteAppClient(DjangoViteAppClient):
    def get_production_server_url(self, path):
        # Dashboard chunks import the entry by its Vite filename. Adding a
        # Django hash here makes the browser run the entire entry twice.
        if path.startswith("vite/") and path.endswith((".js", ".mjs")):
            name = posixpath.join(self.static_url_prefix.strip("/"), path)
            return urljoin(settings.STATIC_URL, name)
        return super().get_production_server_url(path)


class ViteWhiteNoiseMiddleware(WhiteNoiseMiddleware):
    def immutable_file_test(self, path, url):
        # Vite appends an eight-character content hash. Keep WhiteNoise's
        # standard Django manifest check for all other files.
        name = url.removeprefix(self.static_prefix)
        if re.fullmatch(r"vite/[^/]+-[A-Za-z0-9_-]{8}\.m?js", name):
            return True
        return super().immutable_file_test(path, url)
