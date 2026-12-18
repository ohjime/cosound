from django.conf import settings
from django.core import signing
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.debug import sensitive_variables
from ninja import NinjaAPI
from ninja.errors import AuthenticationError, HttpError
from ninja.security import APIKeyHeader
from ninja.throttling import AuthRateThrottle

from app.sound_links import PRIVATE_MEDIA_SECONDS, manifest_sound_url, private_storage_url
from core.eligibility import eligible_sounds, private_exclusions
from core.models import Player, Sound
from core.player_mix import player_mix
from core.spatial_room import ReceiverPresence, register_outputs
from receivers.auth import authenticate_player
from receivers.models import Receiver

api = NinjaAPI()


class PlayerTokenAuth(APIKeyHeader):
    param_name = "X-API-Key"

    @sensitive_variables("key")
    def authenticate(self, request, key):
        credentials = authenticate_player(key)
        if credentials is None:
            return None
        # Keep request.auth (and the throttle key) scoped to the player.
        request.receiver = credentials.receiver
        return credentials.player


class PlayerRateThrottle(AuthRateThrottle):
    """Renames and identical player names must not change/share rate limits."""

    scope = "player"

    def get_cache_key(self, request):
        return self.cache_format % {"scope": self.scope, "ident": request.auth.pk}


class PresenceThrottle(PlayerRateThrottle):
    # Heartbeats from many installations must not consume their playback reads.
    scope = "player-presence"


def _private_access(request):
    # A legacy key is also printed on NFC tags. It is not proof of device
    # identity, even while legacy authentication remains enabled.
    receiver = getattr(request, "receiver", None)
    return bool(settings.OPERATOR_DASHBOARD_ENABLED and receiver and receiver.player_id == request.auth.pk)


def _private_url(request, sound):
    url = private_storage_url(sound.file)
    if url is not None:
        return url
    # Local storage has no expiring URL API. Bind the grant to this exact
    # private key, player and device without including any receiver secret.
    grant = signing.dumps(
        [request.receiver.pk, request.auth.pk, sound.pk, sound.file.name],
        salt="receiver.media",
    )
    return reverse(f"{api.urls_namespace}:private_file", kwargs={"grant": grant})


@api.get("/media/{grant}.flac", url_name="private_file", include_in_schema=False)
def private_file(request, grant: str):
    if not settings.OPERATOR_DASHBOARD_ENABLED:
        raise Http404
    try:
        receiver_id, player_id, sound_id, key = signing.loads(
            grant, salt="receiver.media", max_age=PRIVATE_MEDIA_SECONDS,
        )
    except signing.BadSignature:
        raise Http404
    if not Receiver.objects.filter(pk=receiver_id, player_id=player_id, revoked_at=None).exists():
        raise Http404
    sound = Sound.objects.filter(pk=sound_id, private_player_id=player_id, file=key).first()
    if sound is None or private_storage_url(sound.file) is not None:
        raise Http404
    response = FileResponse(sound.file.open("rb"), content_type="audio/flac")
    add_never_cache_headers(response)
    return response


@api.get(
    "/manifest",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_manifest(request, response: HttpResponse = None) -> dict[str, str]:
    """Return the player's sound library as {sound_id: remote_url}."""
    player: Player = request.auth
    if response is not None:
        add_never_cache_headers(response)
    sounds = eligible_sounds(player) if _private_access(request) else player.program.collection.published()
    return {
        str(sound.pk): request.build_absolute_uri(
            _private_url(request, sound) if sound.private_player_id else manifest_sound_url(sound.file)
        )
        for sound in sounds
        if sound.file
    }


@api.get(
    "/cosound",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_cosound(request, response: HttpResponse = None) -> dict[str, float]:
    """Return the player's latest cosound as {sound_id: gain}."""
    player: Player = request.auth
    if response is not None:
        add_never_cache_headers(response)
    blocked = private_exclusions(
        player, [layer.sound_id for layer in player.playing.layers], include_private=_private_access(request),
    )
    return {
        str(layer.sound_id): 0.0 if player.output_silenced else layer.sound_gain
        for layer in player.playing.layers if layer.sound_id not in blocked
    }


@api.post(
    "/spatial/presence",
    auth=PlayerTokenAuth(),
    throttle=[PresenceThrottle(settings.PLAYER_API_RATE)],
)
@transaction.atomic
def report_spatial_presence(request, payload: ReceiverPresence):
    if request.receiver is not None:
        # Serialize first reports and commit the binding only with the outputs.
        receiver = Receiver.objects.select_for_update().filter(
            pk=request.receiver.pk, player=request.auth, revoked_at=None,
        ).first()
        if receiver is None:
            raise AuthenticationError()
        if receiver.instance_id is None:
            receiver.instance_id = payload.instance_id
            receiver.save(update_fields=["instance_id"])
        elif receiver.instance_id != payload.instance_id:
            raise HttpError(403, "Receiver cannot report for this instance.")
    register_outputs(request.auth.pk, payload)
    return {"ok": True}


@api.get(
    "/player",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_player(request, response: HttpResponse = None) -> dict:
    """Return player details and the currently playing cosound layers."""
    player: Player = request.auth
    if response is not None:
        add_never_cache_headers(response)
    chime = player.program.chime
    return {
        "player_id": player.pk,
        "name": player.name,
        "manager_id": player.manager_id,
        "manager": player.manager.name,
        "location": player.location,
        "bio": player.bio,
        "photo": request.build_absolute_uri(player.photo.url) if player.photo else "",
        "runtime": {
            "state_refresh_interval_seconds": player.state_refresh_interval_seconds,
            "output_delays_ms": player.output_delays_ms,
        },
        "chime": {
            "url": request.build_absolute_uri(chime.url) if chime else "",
            "version": player.program.chime_version,
            # Sent for the built-in tone as well as an upload: the player
            # applies it to whichever one-shot it ends up sounding.
            "volume": 0 if player.output_silenced else player.program.chime_volume,
        },
        **player_mix(player, include_private=_private_access(request)),
    }


# Resolve the NinjaAPI's URLs exactly once. django-ninja refuses to attach the
# same NinjaAPI instance twice (ConfigError on a duplicate namespace), so both
# mount points — "/api/" in config.urls and "/" in config.urls_api (the
# api.cosound.ca subdomain) — must reuse this single tuple.
api_urls = api.urls
