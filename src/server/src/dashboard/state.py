"""Public-to-operators projection. Never serialize a model or a receiver frame."""

import time

from core.models import Sound
from core.spatial_room import room_snapshot, room_speakers

from .events import dashboard_version


def _mix(player):
    layers = player.playing.layers
    sounds = Sound.objects.select_related("artist").in_bulk([layer.sound_id for layer in layers])
    mix = []
    for layer in layers:
        sound = sounds.get(layer.sound_id)
        mix.append({
            "sound_id": layer.sound_id,
            "title": sound.title if sound else f"Sound {layer.sound_id}",
            "artist": sound.artist_name if sound else "",
            "artwork_url": sound.art.url if sound and sound.art else "",
            "gain": layer.sound_gain,
        })
    return mix


def _room(player):
    # Reuse the admin's physical-speaker grouping, motion inheritance and TTL.
    # A disconnected leader can still hold the position for linked members.
    room = room_snapshot(player, admin=True)
    seen = {
        leader.output_id: max((m.last_seen.timestamp() for m in members if m.last_seen), default=None)
        for leader, members in room_speakers(player.pk)
    }
    speakers = []
    for item in room["speakers"]:
        channels = item["channels"]
        speakers.append({
            "id": item["id"], "name": item["name"],
            "channel": channels[0], "channels": channels,
            "x": item["x"], "y": item["y"],
            "group": item["id"] if len(channels) > 1 else None,
            "in_use": item["in_use"], "online": item["online"],
            "last_seen": seen.get(item["id"]),
        })
    return {
        "enabled": room["enabled"], "revision": room["revision"],
        "speakers": speakers, "tracks": room["tracks"],
    }


def build_player_state(player, *, version=None):
    """Call with an authorized Player. Pass the version read before loading it."""
    if version is None:
        version = dashboard_version(player.pk)
        player.refresh_from_db()
    control = {}
    for field in ("control_mode", "control_hold_until"):
        if hasattr(player, field):
            control[field] = getattr(player, field)
    return {
        "version": version,
        "player": {"id": player.pk, "name": player.name, **control},
        "mix": _mix(player),
        "sleeping": player.sleeping,
        "playback_sync": {
            key: player.playback_sync.get(key)
            for key in ("revision", "effective_at", "fade_seconds")
        },
        "room": _room(player),
        "server_time": time.time(),
    }
