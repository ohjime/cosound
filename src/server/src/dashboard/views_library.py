"""Private, player-scoped card maker and library."""

import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from app.sound_links import private_storage_url
from core.eligibility import eligible_sounds
from core.models import MAX_ALGORITHM_LAYERS, Player
from core.renderer import render_markdown
from library.forms import NewSoundForm
from library.uploads import UploadUnavailable, prepared_sound
from library.utils import get_empty_layer

from .events import notify_dashboard
from .permissions import can_operate
from .state import build_player_state
from .views import dashboard_required, render_tab
from .views_playing import _apply, _discussion, _expected, _mix_choices


@dashboard_required
@require_GET
def library(request, player):
    sounds = eligible_sounds(player)
    return render_tab(
        request, player, "library",
        sounds=sounds.select_related("artist").order_by("-created_at", "-pk"),
        mixes=_mix_choices(request.user, sounds),
        body_html=render_markdown(player.program.post.article),
        draft=[get_empty_layer()], max_seconds=settings.SOUND_MAX_SECONDS, max_layers=MAX_ALGORITHM_LAYERS,
        **_discussion(request, player),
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


@dashboard_required
@require_POST
def create(request, player):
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

    form = NewSoundForm(request.POST, request.FILES, artwork_required=False)
    if not form.is_valid():
        errors = next(iter(form.errors.values()))
        return JsonResponse({"error": errors[0]}, status=400)

    try:
        with prepared_sound(form.cleaned_data, private_player=player) as sound, transaction.atomic():
            locked = get_object_or_404(
                Player.objects.select_related("manager", "program").select_for_update(),
                pk=player.pk,
            )
            if not can_operate(request.user, locked):
                raise Http404
            if expected != _expected(locked):
                raise MixConflict
            # Credit the current manager's display name without creating an
            # Artist or granting access through the public artist library.
            sound.artist_legacy = locked.manager.name
            sound.save()
            if add:
                _apply(locked, request.user, "add", {"sound_id": sound.pk})
            else:
                notify_dashboard(locked.pk, "library")
    except MixConflict:
        return JsonResponse({"state": build_player_state(player)}, status=409)
    except ValidationError as error:
        return JsonResponse({"error": error.messages[0]}, status=400)
    except UploadUnavailable as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse({
        "sound_id": sound.pk, "added": add, "expected": _expected(locked),
        "card_url": reverse("dashboard:library-sound", args=[player.pk, sound.pk]),
    }, status=201)
