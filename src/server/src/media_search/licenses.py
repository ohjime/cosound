"""The same allowlist applies to searches and fresh records at import time."""

import re

from django.conf import settings


FREESOUND_LICENSES = {
    "cc0": "Creative Commons 0",
    "by": "Attribution",
    "by-nc": "Attribution NonCommercial",
}


def allowed_licenses(provider):
    if provider not in ("freesound", "openverse"):
        return ()
    codes = ["cc0", "by"]
    if settings.FREESOUND_ALLOW_NONCOMMERCIAL:
        codes.append("by-nc")
    if provider == "openverse":
        codes.append("pdm")
        if settings.OPENVERSE_ALLOW_SHAREALIKE:
            codes.append("by-sa")
            if settings.FREESOUND_ALLOW_NONCOMMERCIAL:
                codes.append("by-nc-sa")
    return tuple(codes)


def license_details(provider, record):
    """Return (code, canonical deed) only for known, permitted CC paths."""
    license_url = record.get("license" if provider == "freesound" else "license_url")
    if not isinstance(license_url, str):
        return None
    match = re.fullmatch(
        r"https?://(?:www\.)?creativecommons\.org/"
        r"(publicdomain/(?:zero|mark)/1\.0|licenses/by(?:-nc)?(?:-sa)?/(?:1\.0|2\.[05]|3\.0|4\.0)(?:/[a-z]{2})?)"
        r"(?:/deed\.[a-z_-]+)?/?", license_url.lower(),
    )
    if not match:
        return None
    path = match[1]
    slug = path.split("/")[1]
    code = {"zero": "cc0", "mark": "pdm"}.get(slug, slug)
    if code not in allowed_licenses(provider):
        return None
    if provider == "openverse" and record.get("license") != code:
        return None
    return code, f"https://creativecommons.org/{path}/"
