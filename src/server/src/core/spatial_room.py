"""Registration, snapshots and manual placement of synchronized room outputs."""

import math
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from ninja import Schema
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from core.models import Player, Sound, SpatialRoom, SpatialSpeaker
from core.player_events import notify_players_changed


PRESENCE_TTL = timedelta(seconds=90)
CENTER = {"x": 0.5, "y": 0.5}
Channel = Annotated[int, Field(strict=True, ge=0, le=32767)]
Coordinate = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]


class ReceiverPresence(Schema):
    instance_id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    channels: Annotated[list[Channel], Field(max_length=256)]

    @field_validator("channels")
    @classmethod
    def unique_channels(cls, channels):
        if len(set(channels)) != len(channels):
            raise ValueError("Channel numbers must be unique")
        return sorted(channels)


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    x: Coordinate
    y: Coordinate


class SpeakerPlacement(Position):
    id: str


class TrackPlacement(Position):
    sound_id: int


class LayoutEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: Annotated[int, Field(ge=0)]
    enabled: bool
    speakers: list[SpeakerPlacement]
    tracks: list[TrackPlacement]


class OutputTest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[str, StringConstraints(max_length=48)]


class LayoutConflict(Exception):
    pass


def default_speaker_position(slot):
    # Successively bisect the circle, so adding an output never moves another.
    fraction = 0.0
    step = 0.5
    while slot:
        slot, remainder = divmod(slot, 2)
        fraction += remainder * step
        step *= 0.5
    angle = math.tau * fraction
    return 0.5 - 0.4 * math.cos(angle), 0.5 - 0.4 * math.sin(angle)


@transaction.atomic
def register_outputs(player_id, presence):
    # Use the parent row as the shared lock even for the first registration.
    Player.objects.select_for_update().only("pk").get(pk=player_id)
    now = timezone.now()
    outputs = SpatialSpeaker.objects.filter(player_id=player_id)
    expired = outputs.filter(last_seen__lt=now - PRESENCE_TTL).update(last_seen=None)
    receiver = outputs.filter(instance_id=presence.instance_id)
    removed = receiver.filter(linked=True).exclude(channel__in=presence.channels).update(
        linked=False, last_seen=None,
    )
    known = {
        output.channel: output for output in receiver.filter(channel__in=presence.channels)
    }
    joined = sorted(set(presence.channels) - known.keys())
    if joined:
        additions = []
        for slot, channel in enumerate(joined, start=outputs.count()):
            x, y = default_speaker_position(slot)
            additions.append(SpatialSpeaker(
                player_id=player_id, instance_id=presence.instance_id, channel=channel,
                name=presence.name, x=x, y=y, last_seen=now,
            ))
        SpatialSpeaker.objects.bulk_create(additions)
    reconnected = any(not output.linked or output.last_seen is None for output in known.values())
    receiver.filter(channel__in=known).update(linked=True, name=presence.name, last_seen=now)
    if expired or removed or joined or reconnected:
        notify_players_changed([player_id])


def room_snapshot(player, *, admin=False):
    room = SpatialRoom.objects.filter(player_id=player.pk).first()
    enabled = bool(room and room.enabled)
    snapshot = {"version": 1, "enabled": enabled, "speakers": [], "tracks": []}
    if admin:
        snapshot["revision"] = room.revision if room else 0
    elif not enabled:
        return snapshot

    cutoff = timezone.now() - PRESENCE_TTL
    speakers = SpatialSpeaker.objects.filter(player_id=player.pk, linked=True).order_by("pk")
    if not admin:
        speakers = speakers.filter(last_seen__gte=cutoff)
    for speaker in speakers:
        node = {"id": speaker.output_id, "x": speaker.x, "y": speaker.y}
        if admin:
            node.update(
                name=f"{speaker.name} · Ch {speaker.channel + 1}",
                online=speaker.last_seen is not None and speaker.last_seen >= cutoff,
            )
        snapshot["speakers"].append(node)

    ids = [layer.sound_id for layer in player.playing.layers]
    titles = {}
    if admin:
        titles = dict(Sound.objects.filter(pk__in=ids).values_list("pk", "title"))
    else:
        # A removed layer may still be audible during its synchronized fade.
        ids.extend(layer["sound_id"] for layer in player.playback_sync.get("previous_layers", []))
    positions = room.track_positions if room else {}
    for sound_id in dict.fromkeys(ids):
        node = {"sound_id": sound_id, **positions.get(str(sound_id), CENTER)}
        if admin:
            node["title"] = titles.get(sound_id) or f"Sound {sound_id}"
        snapshot["tracks"].append(node)
    return snapshot


@transaction.atomic
def apply_layout(player_id, edit):
    player = Player.objects.select_for_update().get(pk=player_id)
    room, _ = SpatialRoom.objects.get_or_create(player_id=player_id)
    if edit.revision != room.revision:
        raise LayoutConflict("Another edit was saved. Reload the map to see the latest positions.")
    outputs = {
        speaker.output_id: speaker
        for speaker in SpatialSpeaker.objects.filter(player_id=player_id, linked=True)
    }
    playing = {layer.sound_id for layer in player.playing.layers}
    if any(node.id not in outputs for node in edit.speakers) or any(
        node.sound_id not in playing for node in edit.tracks
    ):
        raise LayoutConflict("The linked outputs or playing tracks changed. Reload the map.")
    if (len({node.id for node in edit.speakers}) != len(edit.speakers)
            or len({node.sound_id for node in edit.tracks}) != len(edit.tracks)):
        raise ValueError("Each speaker or track may be placed only once per edit.")

    moved = []
    for node in edit.speakers:
        speaker = outputs[node.id]
        if (node.x, node.y) != (speaker.x, speaker.y):
            speaker.x, speaker.y = node.x, node.y
            moved.append(speaker)
    if moved:
        SpatialSpeaker.objects.bulk_update(moved, ["x", "y"])
    changed = bool(moved) or room.enabled != edit.enabled
    for node in edit.tracks:
        key = str(node.sound_id)
        position = {"x": node.x, "y": node.y}
        if room.track_positions.get(key, CENTER) != position:
            room.track_positions[key] = position
            changed = True
    if changed:
        room.enabled = edit.enabled
        room.revision += 1
        room.save(update_fields=["enabled", "revision", "track_positions"])
        notify_players_changed([player.pk])
    return room_snapshot(player, admin=True)


def online_output(player_id, output_id):
    """The linked, currently announced output with this map ID, if any."""
    instance, _, channel = output_id.rpartition(":")
    if not channel.isdigit():
        return None
    try:
        instance = UUID(instance)
    except ValueError:
        return None
    return SpatialSpeaker.objects.filter(
        player_id=player_id, instance_id=instance, channel=int(channel), linked=True,
        last_seen__gte=timezone.now() - PRESENCE_TTL,
    ).first()
