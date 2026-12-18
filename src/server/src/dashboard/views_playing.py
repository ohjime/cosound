import json
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from core.discussion import build_discussion_context
from core.eligibility import eligible_sounds
from core.models import MAX_ALGORITHM_LAYERS, Cosound, Player, Prediction
from core.predict import Algorithm, _end_current_exposure
from library.models import SoundMix
from media_search.views import media_search_context

from .permissions import can_operate
from .state import algorithm_enabled, build_player_state, sound_card_info
from .views import dashboard_required, render_tab

MAX_MANUAL_LAYERS = 8


def _discussion(request, player):
    return build_discussion_context(
        player.program.post, request.user, request.GET.get("page", 1),
        discussion_url=reverse("dashboard:discussion", kwargs={"player_id": player.pk}),
        comment_url="", dom_id="dashboard-discussion",
    )


def _mix_choices(user, sounds):
    # Each sound can occur only once in a player mix. Never offer partial loads.
    return (
        SoundMix.objects.filter(creator=user)
        .alias(
            size=Count("cosound__soundlayer"),
            available=Count(
                "cosound__soundlayer__sound_id", distinct=True,
                filter=Q(cosound__soundlayer__sound_id__in=sounds),
            ),
        )
        .filter(size=F("available"), size__range=(1, MAX_MANUAL_LAYERS))
        .order_by("-updated_at").values("id", "title")
    )


def _picker(player, sounds):
    # The add-sound pop-up shows each sound the way the library lists it.
    return [
        {"id": sound.pk, **sound_card_info(player, sound)}
        for sound in sounds.select_related("artist").prefetch_related("tags").order_by("title", "pk")
    ]


def _heading(player):
    # Keep the program's title typography for the room name.
    post = player.program.post
    return {
        "title": player.name,
        "title_size": post.title_size,
        "title_font_css_stack": post.title_font_css_stack,
    }


@dashboard_required
@require_GET
def playing(request, player):
    sounds = eligible_sounds(player)
    return render_tab(
        request, player, "playing",
        sounds=_picker(player, sounds),
        max_layers=MAX_MANUAL_LAYERS, max_seconds=settings.SOUND_MAX_SECONDS,
        **media_search_context(),
        sleep_layers=range(player.program.algorithm_min_layers),
        room_heading=_heading(player),
        **_discussion(request, player),
    )


@dashboard_required
@require_GET
def discussion(request, player):
    return render(request, "dashboard/discussion.html", _discussion(request, player))


def _expected(player):
    # Match the millisecond ISO format of json_script and the state endpoint.
    until = player.control_hold_until
    return {
        "revision": player.playback_sync.get("revision"),
        **({"can_resume": True} if player.can_resume else {}),
        **({"editing_empty": True} if player.playing.editing_empty else {}),
        "control_mode": player.control_mode,
        "control_hold_until": DjangoJSONEncoder().default(until) if until else None,
    }


def _id(data, key):
    value = data.get(key)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValidationError("Select an item first.")
    return value


def _check_sounds(player, ids):
    durations = dict(
        eligible_sounds(player).select_for_update().filter(pk__in=ids)
        .order_by("pk").values_list("pk", "duration")
    )
    if durations.keys() != set(ids):
        raise ValidationError("A sound is unavailable for this player.")
    return durations


def _check_mix(player, ids, *, for_playback):
    if not 1 <= len(ids) <= MAX_MANUAL_LAYERS or len(set(ids)) != len(ids):
        raise ValidationError(f"Choose a mix of 1 to {MAX_MANUAL_LAYERS} distinct sounds.")
    durations = _check_sounds(player, ids)
    if for_playback and len(ids) > MAX_ALGORITHM_LAYERS:
        # Receivers keep whole loops in memory. Include muted layers since
        # the manager can turn them back up without loading another mix.
        clip = settings.SOUND_MAX_SECONDS
        limit = MAX_ALGORITHM_LAYERS * clip
        total = sum(seconds if seconds is not None and seconds > 0 else clip for seconds in durations.values())
        if total > limit:
            raise ValidationError(
                f"For more than {MAX_ALGORITHM_LAYERS} layers, use shorter sounds. "
                f"Combined length must be at most {limit} seconds. Unknown lengths count as {clip} seconds each."
            )


def _save_mix(user, player, title):
    if not isinstance(title, str) or len(title.strip()) > 255 or "\x00" in title:
        raise ValidationError("Enter a mix name up to 255 characters.")
    title = title.strip()
    layers = player.playing.layers
    _check_mix(player, [layer.sound_id for layer in layers], for_playback=False)
    cosound = Cosound.get_or_create_from_layers([(layer.sound_id, layer.sound_gain) for layer in layers])
    owned = SoundMix.objects.filter(creator=user)
    if title and owned.filter(title__iexact=title).exclude(cosound=cosound).exists():
        raise ValidationError("That name is already in your library. Choose a different name.")
    saved, created = SoundMix.objects.get_or_create(creator=user, cosound=cosound, defaults={"title": title})
    if not created and title and saved.title != title:
        raise ValidationError("This mix is already saved. Rename it in your library.")
    return {"id": saved.pk, "title": saved.title}


def _gain(value):
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValidationError("Gain must be between 0 and 1.")
    return float(value)


def _set_gains(player, layers, values):
    """Mute, isolate and the card's volume buttons change several layers at once.

    One write means one playback revision, so the room fades once instead of
    stepping through each layer.
    """
    # Existing legacy mixes can have more layers than today's add limit.
    if not isinstance(values, dict) or not 0 < len(values) <= len(layers):
        raise ValidationError("Choose the layers to change.")
    by_id = {str(layer.sound_id): layer for layer in layers}
    if values.keys() - by_id.keys():
        raise ValidationError("This sound is no longer in the mix.")
    changes = [(by_id[key], _gain(value)) for key, value in values.items()]
    _check_sounds(player, [layer.sound_id for layer, _ in changes])
    for layer, gain in changes:
        layer.sound_gain = gain


def _edit_mix(player, user, action, data):
    layers = player.playing.layers
    if action == "gains":
        _set_gains(player, layers, data.get("gains"))
    elif action in ("gain", "add", "remove"):
        sound_id = _id(data, "sound_id")
        layer = next((item for item in layers if item.sound_id == sound_id), None)
        if action == "add":
            if layer or len(layers) >= MAX_MANUAL_LAYERS:
                raise ValidationError(f"Add up to {MAX_MANUAL_LAYERS} different sounds.")
            if len(layers) >= MAX_ALGORITHM_LAYERS:
                ids = [item.sound_id for item in layers] + [sound_id]
                _check_mix(player, ids, for_playback=True)
            else:
                _check_sounds(player, [sound_id])
            player.playing.add_layer(sound_id)
        elif layer is None:
            raise ValidationError("This sound is no longer in the mix.")
        elif action == "remove":
            layers.remove(layer)
            if not layers:
                player.playing.editing_empty = True
                player.playing.paused = False
        else:
            gain = _gain(data.get("gain"))
            _check_sounds(player, [sound_id])
            layer.sound_gain = gain
    elif action == "stop":
        if not layers or player.playing.paused:
            raise ValidationError("There is no active mix to pause.")
        player.playing.paused = True
    elif action == "resume":
        if not player.can_resume:
            raise ValidationError("There is no paused mix to resume.")
        if not layers:
            player.playing = Prediction(layers=player.stopped_mix)
        player.playing.paused = False
        # The rollback predictor can have scheduled more than today's add
        # limit. Restore that exact mix if its sounds are still eligible.
        _check_sounds(player, [layer.sound_id for layer in player.playing.layers])
    elif action == "load-mix":
        saved = SoundMix.objects.select_for_update().filter(
            creator=user, pk=_id(data, "mix_id"),
        ).first()
        if saved is None:
            raise ValidationError("Mix unavailable.")
        player.playing = Prediction(paused=player.playing.paused)
        for layer in saved.cosound.soundlayer_set.order_by("pk")[:MAX_MANUAL_LAYERS + 1]:
            if not 0 <= layer.gain <= 1:
                raise ValidationError("This mix contains an invalid gain.")
            player.playing.add_layer(layer.sound_id, float(layer.gain))
        _check_mix(player, [layer.sound_id for layer in player.playing.layers], for_playback=True)
    else:
        raise Http404
    player.stopped_mix = []


def _hold_end(now, seconds):
    if type(seconds) is not int or seconds <= 0:
        raise ValidationError("Choose a positive hold duration.")
    try:
        return now + timedelta(seconds=seconds)
    except OverflowError:
        raise ValidationError("Hold duration is too long.")


def _renew_hold(player, now):
    if not algorithm_enabled(player):
        return set()
    deadline = _hold_end(now, settings.OPERATOR_HOLD_DEFAULT_MINUTES * 60)
    if player.control_mode == "algorithm":
        player.control_mode = "operator"
        player.control_hold_until = deadline
        return {"control_mode", "control_hold_until"}
    if player.control_hold_until < deadline:
        player.control_hold_until = deadline
        return {"control_hold_until"}
    return set()


def _apply(player, user, action, data):
    now = timezone.now()
    saved = None
    if action == "algorithm":
        if type(data.get("enabled")) is not bool:
            raise ValidationError("Choose whether to enable the algorithm.")
        action = "return-to-algorithm" if data["enabled"] else "take-control"
        data = {}  # Switching off is always indefinite.

    if action == "wake":
        if player.playing or player.stopped_mix:
            raise ValidationError("This player already has a mix. Resume a paused mix instead.")
        # Explicitly starting a new mix releases an empty operator hold.
        # The outer transaction also rolls that release back on failure.
        if player.control_mode != "algorithm":
            player.control_mode = "algorithm"
            player.control_hold_until = None
            player.save(update_fields=["control_mode", "control_hold_until"])
        error = Algorithm.wake_player(player)
        if error:
            raise ValidationError(error)
        fields = set()  # The configured predictor saved the mix and its timeline.
    elif action in ("sleep", "off"):
        # In standby a listener can wake the room. Off uses the same
        # indefinite operator hold that blocks automatic and NFC wake-ups.
        _end_current_exposure(player, now)
        player.playing = Prediction.new()
        player.stopped_mix = []
        player.control_mode = "algorithm" if action == "sleep" else "operator"
        player.control_hold_until = None
        fields = {"playing", "current_exposure", "stopped_mix", "control_mode", "control_hold_until"}
    elif action == "mute":
        if type(data.get("muted")) is not bool:
            raise ValidationError("Choose mute or unmute.")
        player.muted = data["muted"]
        fields = {"muted", "playing"}
    elif action == "return-to-algorithm":
        player.control_mode = "algorithm"
        player.control_hold_until = None
        player.stopped_mix = []
        fields = {"control_mode", "control_hold_until", "stopped_mix"}
    elif action == "take-control":
        seconds = data.get("hold_seconds")
        player.control_mode = "operator"
        player.control_hold_until = _hold_end(now, seconds) if seconds is not None else None
        fields = {"control_mode", "control_hold_until"}
    elif action == "extend":
        if player.control_mode != "operator" or player.control_hold_until is None:
            raise ValidationError("Only a timed hold can be extended.")
        fields = _renew_hold(player, now)
    else:
        fields = _renew_hold(player, now)
        if action == "save-mix":
            saved = _save_mix(user, player, data.get("title", ""))
        else:
            if player.stopped_mix:
                fields.add("stopped_mix")
            _edit_mix(player, user, action, data)
            _end_current_exposure(player, now)
            if fields == {"control_hold_until"}:
                # Keep the mix-only receiver event for successive fader moves.
                # Both writes share the row lock and the mix save below sends
                # the dashboard invalidation for both after commit.
                Player.objects.filter(pk=player.pk).update(control_hold_until=player.control_hold_until)
                fields.clear()
            fields.update(["playing", "current_exposure"])

    # Player.save owns the playback revision, shared epoch and fade envelope.
    if fields:
        player.save(update_fields=fields)
    return JsonResponse({"expected": _expected(player), "saved_mix": saved})


def command(request, player_id, action):
    # A JSON command must never follow the page gate to a sign-in form.
    if not request.user.is_authenticated:
        raise Http404
    return _command(request, player_id, action=action)


@dashboard_required
@require_POST
def _command(request, player, action):
    try:
        data = json.loads(request.body) if request.content_type == "application/json" else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("expected"), dict):
        return JsonResponse({"error": "Send JSON with the expected player state."}, status=400)

    try:
        with transaction.atomic():
            player = get_object_or_404(
                Player.objects.select_related("manager", "program").select_for_update(),
                pk=player.pk,
            )
            if not can_operate(request.user, player):
                raise Http404
            if data["expected"] != _expected(player):
                return JsonResponse({"state": build_player_state(player)}, status=409)
            return _apply(player, request.user, action, data)
    except ValidationError as error:
        return JsonResponse({"error": error.messages[0]}, status=400)
