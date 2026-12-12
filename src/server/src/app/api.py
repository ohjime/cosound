from django.conf import settings
from ninja import NinjaAPI
from ninja.security import APIKeyHeader
from ninja.throttling import AuthRateThrottle

from app.sound_links import manifest_sound_url
from core.models import Player
from core.player_mix import player_mix
from core.spatial_room import ReceiverPresence, register_outputs

api = NinjaAPI()


class PlayerTokenAuth(APIKeyHeader):
    param_name = "X-API-Key"

    def authenticate(self, request, key):
        try:
            return Player.objects.select_related("program", "manager").get(token=key)
        except Player.DoesNotExist:
            return None


class PlayerRateThrottle(AuthRateThrottle):
    """Renames and identical player names must not change/share rate limits."""

    scope = "player"

    def get_cache_key(self, request):
        return self.cache_format % {"scope": self.scope, "ident": request.auth.pk}


class PresenceThrottle(PlayerRateThrottle):
    # Heartbeats from many installations must not consume their playback reads.
    scope = "player-presence"


@api.get(
    "/manifest",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_manifest(request) -> dict[str, str]:
    """Return the player's sound library as {sound_id: remote_url}."""
    player: Player = request.auth
    return {
        str(sound.pk): request.build_absolute_uri(manifest_sound_url(sound.file))
        for sound in player.program.collection.published()
        if sound.file
    }


@api.get(
    "/cosound",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_cosound(request) -> dict[str, float]:
    """Return the player's latest cosound as {sound_id: gain}."""
    player: Player = request.auth
    return {
        str(layer.sound_id): layer.sound_gain
        for layer in player.playing.layers
    }


@api.post(
    "/spatial/presence",
    auth=PlayerTokenAuth(),
    throttle=[PresenceThrottle(settings.PLAYER_API_RATE)],
)
def report_spatial_presence(request, payload: ReceiverPresence):
    register_outputs(request.auth.pk, payload)
    return {"ok": True}


@api.get(
    "/player",
    auth=PlayerTokenAuth(),
    throttle=[PlayerRateThrottle(settings.PLAYER_API_RATE)],
)
def get_player(request) -> dict:
    """Return player details and the currently playing cosound layers."""
    player: Player = request.auth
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
            "volume": player.program.chime_volume,
        },
        **player_mix(player),
    }


# Resolve the NinjaAPI's URLs exactly once. django-ninja refuses to attach the
# same NinjaAPI instance twice (ConfigError on a duplicate namespace), so both
# mount points — "/api/" in config.urls and "/" in config.urls_api (the
# api.cosound.ca subdomain) — must reuse this single tuple.
api_urls = api.urls
