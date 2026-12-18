"""Operator-only media search and selection. Original files stay server-side."""

from django import forms
from django.conf import settings
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from dashboard.views import dashboard_required

from . import oauth, providers
from .licenses import allowed_licenses


def _enabled(provider):
    return {
        "freesound": settings.FREESOUND_ENABLED,
        "openverse": settings.OPENVERSE_ENABLED,
    }.get(provider, False)


def media_search_context():
    # Rendering the maker must not depend on OAuth, quotas, or provider uptime.
    return {
        "freesound_enabled": _enabled("freesound"),
        "openverse_enabled": _enabled("openverse"),
        "freesound_licenses": allowed_licenses("freesound"),
        "openverse_licenses": allowed_licenses("openverse"),
    }


class SearchForm(forms.Form):
    q = forms.CharField(max_length=120)
    license = forms.CharField(required=False)
    min_duration = forms.FloatField(required=False, min_value=0)
    max_duration = forms.FloatField(required=False, min_value=0)


def _error(message):
    return JsonResponse({"error": str(message)}, status=400)


@dashboard_required
@require_GET
def search(request, player):
    provider = request.GET.get("provider")
    if not _enabled(provider):
        raise Http404
    form = SearchForm(request.GET)
    if not form.is_valid():
        return _error(next(iter(form.errors.values()))[0])
    data = form.cleaned_data
    license = data["license"]
    if license and license not in allowed_licenses(provider):
        return _error("Choose an available licence.")
    options = {"license": license}
    if provider == "freesound":
        low = data["min_duration"] or 0
        high = data["max_duration"]
        if high is None:
            high = settings.SOUND_MAX_SECONDS
        if not low < high <= settings.SOUND_MAX_SECONDS:
            return _error(f"Choose increasing duration bounds up to {settings.SOUND_MAX_SECONDS} seconds.")
        options.update(min_duration=low, max_duration=high)
    try:
        results = providers.search(provider, data["q"], **options)
        available = provider != "freesound" or oauth.connected()
    except providers.ProviderError as error:
        return _error(error)
    if provider == "openverse":
        for item in results:
            item["preview_url"] = reverse("dashboard:media-preview", args=[player.pk, item["id"]])
    return JsonResponse({"results": results, "import_available": available})


@dashboard_required
@require_GET
def artwork_preview(request, player, identifier):
    # Same origin, so content blockers and networks that block Openverse
    # still show the artwork the import would fetch server-side.
    if not _enabled("openverse"):
        raise Http404
    try:
        body, content_type = providers.artwork_thumbnail(identifier)
    except providers.ProviderError:
        return HttpResponse(status=502)
    response = HttpResponse(body, content_type=content_type)
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


class ImportForm(forms.Form):
    freesound_id = forms.RegexField(r"^[1-9][0-9]*$", max_length=20, required=False)
    openverse_id = forms.UUIDField(required=False)


@dashboard_required
@require_POST
def import_sound(request, player):
    # Both the upload and import forms use the same revision-checked write.
    from dashboard.views_library import create_private_sound

    if not settings.FREESOUND_ENABLED and not settings.OPENVERSE_ENABLED:
        raise Http404
    form = ImportForm(request.POST)
    if not form.is_valid():
        return _error("Select a valid sound or artwork.")
    sources = {}
    for provider, field in (("freesound", "file"), ("openverse", "art")):
        provider_id = form.cleaned_data[f"{provider}_id"]
        if provider_id:
            if not _enabled(provider):
                raise Http404
            if field in request.FILES:
                return _error("Choose one source for each file.")
            sources[field] = (provider, str(provider_id))
    if not sources or ("file" not in sources and "file" not in request.FILES):
        return _error("Select a sound and choose at least one item to import.")
    try:
        return create_private_sound(request, player, sources=sources)
    except providers.ProviderError as error:
        return _error(error)
