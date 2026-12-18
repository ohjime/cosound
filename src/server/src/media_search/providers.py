"""Search metadata and re-check a fresh provider record before each import."""

import re
from contextlib import contextmanager
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from django.conf import settings
from django.core.cache import cache
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.views.decorators.debug import sensitive_variables

from core.validators import SOUND_MAX_BYTES
from library.forms import ARTWORK_MAX_BYTES

from . import oauth
from .licenses import FREESOUND_LICENSES, allowed_licenses, license_details
from .transport import ProviderError, download_to, get_bytes, get_json, https_url


OPENVERSE_API = "https://api.openverse.org/v1/"
SOUND_FIELDS = "id,name,url,username,license,duration,filesize,type,previews"
PAGE_SIZE = 12
THUMBNAIL_MAX_BYTES = 2 * 1024**2


@sensitive_variables()
def _authorization(provider):
    if provider == "freesound" and settings.FREESOUND_ENABLED:
        if not settings.FREESOUND_CLIENT_SECRET:
            raise ProviderError("Ask an administrator to set the Freesound API key.")
        return "Token " + settings.FREESOUND_CLIENT_SECRET
    if provider != "openverse" or not settings.OPENVERSE_ENABLED:
        raise ProviderError("This provider is disabled. Upload a file instead.")
    client, secret = settings.OPENVERSE_CLIENT_ID, settings.OPENVERSE_CLIENT_SECRET
    if not client and not secret:
        return ""
    if not client or not secret:
        raise ProviderError("Ask an administrator to check the Openverse credentials.")
    key = "openverse:" + sha256(f"{client}:{secret}".encode()).hexdigest()
    token = cache.get(key)
    if not token:
        data = get_json(OPENVERSE_API + "auth_tokens/token/", form={
            "grant_type": "client_credentials", "client_id": client, "client_secret": secret,
        })
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise ProviderError("Openverse could not authorize the application.")
        ttl = data.get("expires_in")
        if isinstance(ttl, int) and ttl > 60:
            cache.set(key, token, min(ttl - 60, 3600))
    return "Bearer " + token


def _id(provider, raw):
    if provider == "freesound":
        return str(raw) if re.fullmatch(r"[1-9][0-9]{0,19}", str(raw)) else ""
    try:
        return str(UUID(str(raw)))
    except ValueError:
        return ""


def _text(raw):
    return re.sub(r"[\x00\ud800-\udfff]", "", raw).strip() if isinstance(raw, str) else ""


def _item(provider, record):
    if not isinstance(record, dict) or not (identifier := _id(provider, record.get("id"))):
        return None
    license = license_details(provider, record)
    if not license:
        return None
    code, deed = license
    duration = None
    if provider == "freesound":
        title = _text(record.get("name"))
        creator = _text(record.get("username"))
        source = https_url(record.get("url"))
        previews = record.get("previews")
        preview = ""
        if isinstance(previews, dict):
            preview = https_url(previews.get("preview-hq-mp3")) or https_url(previews.get("preview-lq-mp3"))
            if preview and not ("." + urlsplit(preview).hostname).endswith(".freesound.org"):
                preview = ""
        duration = record.get("duration")
        if type(duration) not in (int, float) or not 0 < duration <= settings.SOUND_MAX_SECONDS:
            return None
        attribution = ""
    else:
        title = _text(record.get("title")) or "Untitled artwork"
        creator = _text(record.get("creator"))
        source = https_url(record.get("foreign_landing_url"))
        # Openverse sends thumbnails with Cross-Origin-Resource-Policy:
        # same-origin, so browsers refuse them on our pages. The search view
        # points previews at thumbnail() below instead.
        preview = ""
        attribution = _text(record.get("attribution"))
    if not title or not source or len(creator) > 255 or (not creator and code.startswith("by")):
        return None
    creator = creator or "Unknown creator"
    return {
        "id": identifier, "title": title[:255], "creator": creator, "source_url": source,
        "license": code, "license_url": deed, "duration": duration, "preview_url": preview,
        "attribution": attribution or f"“{title}” by {creator} ({code.upper()})",
    }


@sensitive_variables("authorization")
def search(provider, query, *, license="", min_duration=0, max_duration=None):
    codes = allowed_licenses(provider)
    if license:
        if license not in codes:
            raise ProviderError("Choose an available licence.")
        codes = (license,)
    authorization = _authorization(provider)
    if provider == "freesound":
        low = min_duration or 0
        high = settings.SOUND_MAX_SECONDS if max_duration is None else max_duration
        if not 0 <= low < high <= settings.SOUND_MAX_SECONDS:
            raise ProviderError(f"Choose durations up to {settings.SOUND_MAX_SECONDS} seconds.")
        terms = " OR ".join(f'"{FREESOUND_LICENSES[code]}"' for code in codes)
        endpoint = oauth.FREESOUND_API + "search/"
        params = {
            "query": query, "fields": SOUND_FIELDS,
            "filter": f"duration:[{low} TO {high}] license:({terms})",
        }
    else:
        endpoint = OPENVERSE_API + "images/"
        params = {"q": query, "license": ",".join(codes), "extension": "jpg,png,webp,gif"}
    data = get_json(endpoint + "?" + urlencode(dict(params, page_size=PAGE_SIZE)), authorization)
    records = data.get("results")
    if not isinstance(records, list):
        raise ProviderError("The provider returned invalid search results. Try again later.")
    results = []
    for record in records[:PAGE_SIZE]:
        item = _item(provider, record)
        if not item or item["license"] not in codes:
            continue
        if provider == "freesound" and not low <= item["duration"] <= high:
            continue
        results.append(item)
    return results


@contextmanager
@sensitive_variables()
def import_media(provider, provider_id):
    """Use only a validated ID from the client, never its URLs or credits."""
    identifier = _id(provider, provider_id)
    if not identifier:
        raise ProviderError("Select a valid provider item.")
    authorization = _authorization(provider)
    audio = provider == "freesound"
    if audio:
        endpoint = oauth.FREESOUND_API + f"sounds/{identifier}/"
        record = get_json(endpoint + "?fields=" + SOUND_FIELDS, authorization)
        duration = record.get("duration")
        if isinstance(duration, (float, int)) and duration > settings.SOUND_MAX_SECONDS:
            raise ProviderError(f"Choose a sound up to {settings.SOUND_MAX_SECONDS} seconds.")
        size = record.get("filesize")
        if isinstance(size, (float, int)) and size > SOUND_MAX_BYTES:
            raise ProviderError("Choose a sound up to 50 MB.")
    else:
        record = get_json(OPENVERSE_API + f"images/{identifier}/", authorization)
    item = _item(provider, record)
    if not item or item["id"] != identifier:
        raise ProviderError("This item’s licence or metadata could not be verified. Choose another result.")
    if audio:
        url, limit = endpoint + "download/", SOUND_MAX_BYTES
        authorization = "Bearer " + oauth.access_token()
        extension = _text(record.get("type")).lower()
        if extension not in {"wav", "flac", "ogg", "mp3", "aif", "aiff"}:
            extension = "audio"  # S8 detects audio by content and stores FLAC.
    else:
        url, limit = https_url(record.get("url")), ARTWORK_MAX_BYTES
        if not url:
            raise ProviderError("This image has no secure download link.")
        authorization = ""
        extension = (_text(record.get("filetype")) or urlsplit(url).path.rsplit(".", 1)[-1]).lower()
        if extension not in {"png", "webp", "gif", "jpg", "jpeg"}:
            extension = "jpg"
    metadata = {key: item[key] for key in ("source_url", "creator", "license", "license_url", "attribution")}
    metadata.update(provider=provider, provider_id=identifier)
    try:
        upload = TemporaryUploadedFile(f"{identifier}.{extension}", None, 0, None)
    except OSError:
        raise ProviderError("Temporary storage is unavailable. Try again later.") from None
    with upload:
        download_to(upload, url, authorization, limit)
        yield upload, metadata


def _image_type(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


@sensitive_variables("authorization")
def thumbnail(provider_id):
    """Fetch an Openverse thumbnail and serve it only if it really is an image."""
    identifier = _id("openverse", provider_id)
    if not identifier:
        raise ProviderError("Select a valid provider item.")
    authorization = _authorization("openverse")
    data = get_bytes(OPENVERSE_API + f"images/{identifier}/thumb/", authorization, THUMBNAIL_MAX_BYTES)
    kind = _image_type(data)
    if not kind:
        raise ProviderError("The provider returned an invalid image.")
    return data, kind
