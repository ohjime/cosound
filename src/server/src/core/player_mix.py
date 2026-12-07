"""Playback fields shared by the HTTP snapshot and live room updates."""
from core.models import Sound
from core.spatial_room import room_snapshot


def player_mix(player):
    sounds = Sound.objects.using(player._state.db).select_related("artist").in_bulk(
        [layer.sound_id for layer in player.playing.layers]
    )
    return {
        "program_id": player.program_id,
        "playback_sync": player.playback_sync,
        "sleeping": player.sleeping,
        "activated_at": player.activated_at.isoformat() if player.activated_at else None,
        "spatial_room": room_snapshot(player),
        "program_effects_enabled": player.program_effects_enabled,
        "track_reverb": {
            "default": player.program.reverb_send_percent / 100,
            "sounds": {
                str(sound_id): percent / 100
                for sound_id, percent in player.program.track_reverb_overrides.values_list("sound_id", "send_percent")
            },
        },
        "layers": [
            {
                "sound_id": layer.sound_id,
                "title": (
                    sounds[layer.sound_id].title
                    if layer.sound_id in sounds
                    else f"Sound {layer.sound_id}"
                ),
                "artist": (
                    sounds[layer.sound_id].artist_name
                    if layer.sound_id in sounds
                    else ""
                ),
                "gain": layer.sound_gain,
            }
            for layer in player.playing.layers
        ],
    }
