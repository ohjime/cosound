"""Private, player-scoped card maker and library."""

import json

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from app.sound_links import private_storage_url
from core.eligibility import eligible_sounds
from core.models import Player, Sound
from core.renderer import render_markdown
from library.forms import NewSoundForm
from library.uploads import UploadUnavailable, prepared_sound
from media_search.imports import save_credits, source_files
from media_search.views import media_search_context

from .events import notify_dashboard
from .permissions import can_operate
from .state import build_player_state, can_edit_sound, edit_info, sound_card_info, sound_credits
from .views import dashboard_required, render_tab
from .views_playing import MAX_MANUAL_LAYERS, _apply, _discussion, _expected, _mix_choices


@dashboard_required
@require_GET
def library(request, player):
    sounds = eligible_sounds(player)
    return render_tab(
        request, player, "library",
        sounds=sounds.select_related("artist").prefetch_related("media_imports").order_by("-created_at", "-pk"),
        mixes=_mix_choices(request.user, sounds),
        body_html=render_markdown(player.program.post.article),
        max_seconds=settings.SOUND_MAX_SECONDS, max_layers=MAX_MANUAL_LAYERS,
        **_discussion(request, player), **media_search_context(),
    )


@dashboard_required
@require_GET
def detail(request, player, sound_id):
    if not 0 < sound_id < 2**63:
        raise Http404
    sound = get_object_or_404(eligible_sounds(player), pk=sound_id)
    return render(request, "dashboard/library_sound.html", {"player": player, "sound": sound})


@dashboard_required
@require_GET
def media(request, player, sound_id, kind):
    if kind not in ("audio", "art") or not 0 < sound_id < 2**63:
        raise Http404
    sound = get_object_or_404(eligible_sounds(player), pk=sound_id)
    file = sound.file if kind == "audio" else sound.art
    if not file:
        raise Http404
    if not sound.private_player_id:
        return HttpResponseRedirect(file.url)
    url = private_storage_url(file)
    if url:
        return HttpResponseRedirect(url)
    return FileResponse(file.open("rb"))


class MixConflict(Exception):
    pass


class PrivateSoundForm(NewSoundForm):
    artist = forms.CharField(max_length=255, required=False)
    tags = forms.CharField(max_length=350, required=False)


class SoundEditForm(forms.Form):
    """The words and artwork a player's manager may change on their own sound."""
    title = forms.CharField(max_length=255)
    artist = forms.CharField(max_length=255, required=False)
    flavor = forms.CharField(max_length=200, required=False)
    tags = forms.CharField(max_length=350, required=False)
    art = forms.ImageField(required=False)

    clean_art = NewSoundForm.clean_art
    clean_tags = NewSoundForm.clean_tags


@dashboard_required
@require_POST
def edit(request, player, sound_id):
    """Save words and artwork. The audio is baked, so a new take is a new sound."""
    if not 0 < sound_id < 2**63:
        raise Http404
    form = SoundEditForm(request.POST, request.FILES)
    if not form.is_valid():
        field, errors = next(iter(form.errors.items()))
        label = "" if field == "__all__" else f"{field.capitalize()}: "
        return JsonResponse({"error": f"{label}{errors[0]}"}, status=400)
    data = form.cleaned_data
    stored = None
    try:
        with transaction.atomic():
            sound = get_object_or_404(
                Sound.objects.select_for_update().filter(created_by_id=player.manager.user_id), pk=sound_id,
            )
            if not can_edit_sound(player, sound):
                raise Http404
            sound.title = data["title"]
            sound.flavor = data["flavor"]
            if not sound.artist_id:
                sound.artist_legacy = data["artist"] or player.manager.name
            if data["art"]:
                replaced = sound.art.name or None
                try:
                    sound.art.save(data["art"].name, data["art"], save=False)
                except Exception as error:
                    raise UploadUnavailable("Storage unavailable. Please retry.") from error
                stored = sound.art.name
                if replaced:
                    storage = sound.art.storage
                    transaction.on_commit(lambda: storage.delete(replaced))
            sound.save()
            sound.tags.set(data["tags"])
            notify_dashboard(player.pk, "mix")
    except UploadUnavailable as error:
        return JsonResponse({"error": str(error)}, status=503)
    except Exception:
        # The row rolled back, so the new artwork belongs to nothing.
        if stored:
            sound.art.storage.delete(stored)
        raise
    return JsonResponse({"sound": {
        "id": sound.pk, **sound_card_info(player, sound), "flavor": sound.flavor or "",
        **edit_info(player, sound),
    }})


@dashboard_required
@require_POST
def create(request, player):
    return create_private_sound(request, player, sources={})


def create_private_sound(request, player, *, sources):
    try:
        expected = json.loads(request.POST.get("expected", ""))
    except (ValueError, RecursionError):
        expected = None
    if not isinstance(expected, dict):
        return JsonResponse({"error": "Send the expected player state."}, status=400)
    action = request.POST.get("action", "add")
    if action not in ("add", "save"):
        return JsonResponse({"error": "Choose create or create and add."}, status=400)
    add = action == "add"
    if expected != _expected(player):
        return JsonResponse({"state": build_player_state(player)}, status=409)

    try:
        with source_files(request.FILES, sources) as (files, credits):
            form = PrivateSoundForm(
                request.POST, files, artwork_required=False,
                source_limit_seconds=settings.SOUND_MAX_SECONDS if "file" in sources else None,
            )
            if not form.is_valid():
                field, errors = next(iter(form.errors.items()))
                label = "" if field == "__all__" else f"{field.capitalize()}: "
                return JsonResponse({"error": f"{label}{errors[0]}"}, status=400)
            sound, locked = _store_sound(request.user, player, expected, add, form.cleaned_data, credits)
    except MixConflict:
        return JsonResponse({"state": build_player_state(player)}, status=409)
    except ValidationError as error:
        return JsonResponse({"error": error.messages[0]}, status=400)
    except UploadUnavailable as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse({
        "sound_id": sound.pk, "added": add, "expected": _expected(locked),
        "card_url": reverse("dashboard:library-sound", args=[player.pk, sound.pk]),
        "sound": {
            "id": sound.pk, **sound_card_info(locked, sound),
            "flavor": sound.flavor or "", "credits": sound_credits(sound),
        },
    }, status=201)


def _store_sound(user, player, expected, add, data, credits):
    # Network, decoding and uploads finish before we lock the player. Any
    # concurrent edit discards the new files, tags and provider records.
    with prepared_sound(data, private_player=player, created_by=user) as sound, transaction.atomic():
        locked = get_object_or_404(
            Player.objects.select_related("manager", "program").select_for_update(),
            pk=player.pk,
        )
        if not can_operate(user, locked):
            raise Http404
        if expected != _expected(locked):
            raise MixConflict
        # The editable display credit never changes the source attribution.
        creator = next((row["creator"] for row in credits if row["provider"] == "freesound"), "")
        sound.artist_legacy = data["artist"] or creator[:255] or locked.manager.name
        sound.save()
        if data["tags"]:
            sound.tags.set(data["tags"])
        save_credits(sound, credits)
        if add:
            _apply(locked, user, "add", {"sound_id": sound.pk})
        else:
            notify_dashboard(locked.pk, "library")
        return sound, locked
