"""Small, bounded HTTPS requests. Asset hosts come from third parties."""

import ipaddress
import json
import re
import socket
import time
from contextlib import contextmanager
from urllib.parse import urlencode, urljoin, urlsplit

import urllib3
from django.views.decorators.debug import sensitive_variables


class ProviderError(Exception):
    """A safe message for the manager, never an upstream error body."""


def https_url(value):
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\ud800-\udfff\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme == "https" and url.port in (None, 443) and url.hostname and url.username is None:
            if re.fullmatch(r"[a-z0-9.-]+", url.hostname) and "." in url.hostname:
                return value
    except ValueError:
        pass
    return ""


def _public_ip(host):
    # Pin the checked address through TLS, even on a redirect, so a DNS
    # change cannot send the download to localhost or an internal service.
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, address in sorted(addresses, key=lambda item: item[0] != socket.AF_INET):
        ip = ipaddress.ip_address(address[0])
        if ip.is_global and not ip.is_multicast and not ip.is_reserved:
            return str(ip)
    raise ProviderError("The provider returned an unsafe download address.")


@contextmanager
@sensitive_variables()
def _response(url, authorization="", form=None, *, download=False):
    headers = {"User-Agent": "CoSound/1.0", "Accept-Encoding": "identity"}
    if authorization:
        headers["Authorization"] = authorization
    if form:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    deadline = time.monotonic() + (15 if download else 6)
    try:
        for _ in range(3):
            if time.monotonic() > deadline:
                raise TimeoutError
            if not https_url(url):
                raise ProviderError("The provider returned an invalid URL.")
            parts = urlsplit(url)
            host = parts.hostname
            headers["Host"] = host
            target = parts.path + ("?" + parts.query if parts.query else "")
            with urllib3.HTTPSConnectionPool(
                _public_ip(host), server_hostname=host, assert_hostname=host,
                cert_reqs="CERT_REQUIRED", timeout=urllib3.Timeout(connect=3, read=4),
            ) as pool:
                with pool.urlopen(
                    "POST" if form else "GET", target, headers=headers.copy(),
                    body=urlencode(form) if form else None, retries=False,
                    redirect=False, preload_content=False, decode_content=False,
                ) as response:
                    if response.status == 429:
                        if download and host == "freesound.org":
                            raise ProviderError(
                                "Freesound’s download limit is 30 per minute and 500 per day. Try later or upload a file."
                            )
                        raise ProviderError("Provider request limit reached. Try again later or upload a file.")
                    if response.status in (401, 403):
                        raise ProviderError("Access denied. Ask an administrator to check the provider connection.")
                    if response.status == 404:
                        raise ProviderError("This item is no longer available. Choose another result.")
                    if response.status == 200:
                        yield response, deadline
                        return
                    if download and response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                        headers.pop("Authorization", None)
                        url = urljoin(url, response.headers["Location"])
                        continue
                    break
    except (urllib3.exceptions.TimeoutError, TimeoutError):
        raise ProviderError("The provider timed out. Try again or upload a file.") from None
    except (urllib3.exceptions.HTTPError, OSError, ValueError, OverflowError, RecursionError):
        pass
    raise ProviderError("The provider is unavailable. Try later or upload a file.")


def _chunks(response, deadline, limit):
    if int(response.headers.get("Content-Length", 0)) > limit:
        raise ProviderError("The provider file is too large. Choose a smaller item.")
    total = 0
    while chunk := response.read1(64 * 1024):
        if time.monotonic() > deadline:
            raise TimeoutError
        total += len(chunk)
        if total > limit:
            raise ProviderError("The provider file is too large. Choose a smaller item.")
        yield chunk
    if total == 0:
        raise ProviderError("The provider returned an empty file. Choose another result.")


@sensitive_variables()
def get_json(url, authorization="", *, form=None):
    with _response(url, authorization, form) as (response, deadline):
        data = json.loads(b"".join(_chunks(response, deadline, 512 * 1024)))
        if isinstance(data, dict):
            return data
    raise ProviderError("The provider returned an invalid response.")


@sensitive_variables()
def get_image(url, authorization, limit, types):
    """A small image with a declared raster type, for same-origin previews."""
    with _response(url, authorization, download=True) as (response, deadline):
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if content_type not in types:
            raise ProviderError("The provider returned an unsupported image.")
        return b"".join(_chunks(response, deadline, limit)), content_type


@sensitive_variables()
def download_to(upload, url, authorization, limit):
    with _response(url, authorization, download=True) as (response, deadline):
        for chunk in _chunks(response, deadline, limit):
            upload.write(chunk)
        upload.size = upload.tell()
        upload.seek(0)
