"""Process-local reuse of signed download URLs for the receiver manifest."""
from functools import lru_cache
from time import time

from django.core.files.storage import default_storage, storages
from storages.backends.s3 import S3Storage


@lru_cache(maxsize=4096)
def _signed_url(storage, name, period):
    return storage.url(name)


def manifest_sound_url(file):
    storage = storages["default"] if file.storage is default_storage else file.storage
    # Temporary credentials can expire before the advertised URL lifetime.
    if (not isinstance(storage, S3Storage) or not storage.access_key
            or not storage.secret_key or storage.security_token or storage.session_profile
            or not storage.querystring_auth or storage.custom_domain):
        return file.url

    # Rotate well before expiry so a receiver has time to download the file.
    reuse_seconds = storage.querystring_expire // 2
    if reuse_seconds < 1:
        return file.url
    return _signed_url(storage, file.name, int(time()) // reuse_seconds)
