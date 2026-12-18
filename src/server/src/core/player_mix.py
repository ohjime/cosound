"""Playback fields shared by the HTTP snapshot and live room updates."""
from core.eligibility import previous_layers
from core.models import Sound
from core.spatial_room import room_snapshot


def player_mix(player, *, include_private=True):
    sync = player.playback_sync
    previous = previous_layers(player)
    sounds = Sound.objects.using(player._state.db).select_related("artist").in_bulk(
        [layer.sound_id for layer in player.playing.layers] + [layer["sound_id"] for layer in previous]
    )
    blocked = {
        pk for pk, sound in sounds.items()
        if sound.private_player_id and (not include_private or sound.private_player_id != player.pk)
    }
    if "previous_layers" in sync:
        sync = {**sync, "previous_layers": [layer for layer in previous if layer["sound_id"] not in blocked]}
    return {
        "program_id": player.program_id,
        "playback_sync": sync,
        "sleeping": player.sleeping,
        "activated_at": player.activated_at.isoformat() if player.activated_at else None,
        "spatial_room": room_snapshot(player, include_private=include_private),
        "program_effects_enabled": player.program_effects_enabled,
        "track_reverb": {
            "default": player.program.reverb_send_percent / 100,
            "sounds": {
                str(sound_id): percent / 100
                for sound_id, percent in player.program.track_reverb_overrides.filter(
                    sound__private_player=None,
                ).values_list("sound_id", "send_percent")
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
                "gain": 0.0 if player.output_silenced else layer.sound_gain,
            }
            for layer in player.playing.layers if layer.sound_id not in blocked
        ],
    }
