"""Registration, snapshots and manual placement of synchronized room outputs."""

import math
from secrets import randbits
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from ninja import Schema
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from django.db.models import Q

from core.eligibility import previous_layers, private_exclusions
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


class Sweep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: Position | None = None
    end: Position | None = None
    points: Annotated[list[Position], Field(min_length=3, max_length=24)] | None = None
    seconds: Annotated[float, Field(ge=1, le=60, allow_inf_nan=False)] = 6


class MotionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sound_id: int
    scope: Literal["program", "room"]
    mode: Literal["sweep", "pingpong", "loop", "shuffle", "stationary", "inherit"]
    path: Sweep | None = None

    @model_validator(mode="after")
    def validate_mode(self):
        path = self.path
        if self.mode in ("sweep", "pingpong"):
            valid = path and path.start and path.end and path.points is None
        elif self.mode == "loop":
            valid = (path and path.start is None and path.end is None and path.points
                     and len({(point.x, point.y) for point in path.points}) >= 3)
        elif self.mode == "shuffle":
            valid = path and path.start is None and path.end is None and path.points is None
        else:
            valid = path is None
        if not valid:
            raise ValueError("Invalid settings for this spatial behavior.")
        if self.mode == "inherit" and self.scope != "room":
            raise ValueError("Only the room can inherit a path.")
        return self


class LayoutEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: Annotated[int, Field(ge=0)]
    enabled: bool
    speakers: list[SpeakerPlacement]
    tracks: list[TrackPlacement]
    motion: MotionEdit | None = None


class OutputTest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[str, StringConstraints(max_length=48)]


class SpeakerEdit(BaseModel):
    """One change to the room's speakers: join outputs into one speaker (the
    first keeps its place), split one, or switch one off or back on."""
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: Annotated[int, Field(ge=0)]
    group: Annotated[list[str], Field(min_length=2, max_length=256)] | None = None
    ungroup: str | None = None
    turn_off: str | None = None
    turn_on: str | None = None

    @model_validator(mode="after")
    def one_action(self):
        actions = (self.group, self.ungroup, self.turn_off, self.turn_on)
        if sum(action is not None for action in actions) != 1:
            raise ValueError("Send exactly one speaker change")
        return self


class LayoutConflict(Exception):
    pass


class InvalidGroup(ValueError):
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


def room_speakers(player_id):
    """Linked outputs as (leader, members): one entry per physical speaker.

    A leader whose own channel has gone away still holds the position of the
    members that remain linked.
    """
    groups = {}
    outputs = SpatialSpeaker.objects.filter(player_id=player_id, linked=True).select_related("group_leader")
    for output in outputs.order_by("pk"):
        leader = output.group_leader or output
        groups.setdefault(leader.pk, (leader, []))[1].append(output)
    return [(leader, sorted(members, key=lambda m: m.channel)) for _, (leader, members) in sorted(groups.items())]


def _label(members):
    channels = " + ".join(f"Ch {member.channel + 1}" for member in members)
    return f"{members[0].name} · {channels}"


def room_snapshot(player, *, admin=False, include_private=True):
    room = SpatialRoom.objects.filter(player_id=player.pk).first()
    enabled = bool(room and room.enabled)
    snapshot = {"version": 1, "enabled": enabled, "speakers": [], "tracks": [], "off": []}
    speakers = room_speakers(player.pk)
    # Switched-off channels stay silent in the room mix and without it, so
    # players need them even while the room mix is disabled.
    snapshot["off"] = [
        member.output_id for leader, members in speakers if not leader.in_use for member in members
    ]
    if admin:
        snapshot["revision"] = room.revision if room else 0
    elif not enabled:
        return snapshot

    cutoff = timezone.now() - PRESENCE_TTL

    def online(output):
        return output.last_seen is not None and output.last_seen >= cutoff

    for leader, members in speakers:
        if admin:
            snapshot["speakers"].append({
                "id": leader.output_id, "x": leader.x, "y": leader.y, "name": _label(members),
                "online": any(online(member) for member in members),
                "channels": [member.channel for member in members],
                "in_use": leader.in_use,
            })
            continue
        if not leader.in_use:
            continue
        # Players receive every output at its speaker's position. The group key
        # lets them treat the channels as one speaker; an older player ignores
        # it and still finds the channels together at that position.
        for member in filter(online, members):
            node = {"id": member.output_id, "x": leader.x, "y": leader.y}
            if len(members) > 1:
                node["group"] = leader.output_id
            snapshot["speakers"].append(node)

    ids = [layer.sound_id for layer in player.playing.layers]
    titles = {}
    if not admin:
        # A removed layer may still be audible during its synchronized fade.
        ids.extend(layer["sound_id"] for layer in previous_layers(player))
    excluded = private_exclusions(player, ids, include_private=include_private)
    ids = [pk for pk in ids if pk not in excluded]
    if admin:
        titles = dict(Sound.objects.filter(pk__in=ids).values_list("pk", "title"))
    positions = room.track_positions if room else {}
    defaults = player.program.track_motion_defaults if player.program_id else {}
    overrides = room.track_motion_overrides if room else {}
    starts = room.track_motion_starts if room else {}
    if admin:
        snapshot["has_program"] = bool(player.program_id)
    for sound_id in dict.fromkeys(ids):
        key = str(sound_id)
        node = {"sound_id": sound_id, **positions.get(key, CENTER)}
        path = overrides.get(key, defaults.get(key))
        if path is not None and key in starts:
            field = "behavior" if "mode" in path else "motion"
            node[field] = {**path, "start_at": starts[key]}
        if admin and key in overrides:
            node["motion_override"] = True
        if admin:
            node["title"] = titles.get(sound_id) or f"Sound {sound_id}"
        snapshot["tracks"].append(node)
    return snapshot


@transaction.atomic
def apply_layout(player_id, edit, *, include_private=True):
    player = Player.objects.select_for_update().get(pk=player_id)
    room, _ = SpatialRoom.objects.get_or_create(player_id=player_id)
    if edit.revision != room.revision:
        raise LayoutConflict("Another edit was saved. Reload the map to see the latest positions.")
    outputs = {leader.output_id: leader for leader, _ in room_speakers(player_id)}
    playing = {layer.sound_id for layer in player.playing.layers}
    playing -= private_exclusions(player, playing, include_private=include_private)
    if any(node.id not in outputs for node in edit.speakers) or any(
        node.sound_id not in playing for node in edit.tracks
    ):
        raise LayoutConflict("The linked outputs or playing tracks changed. Reload the map.")
    if (len({node.id for node in edit.speakers}) != len(edit.speakers)
            or len({node.sound_id for node in edit.tracks}) != len(edit.tracks)):
        raise ValueError("Each speaker or track may be placed only once per edit.")

    motion = edit.motion
    if motion is not None:
        if motion.sound_id not in playing:
            raise LayoutConflict("The playing track changed. Reload the map.")
        if motion.scope == "program" and not player.program_id:
            raise ValueError("This player has no program.")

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
    if motion is not None:
        key = str(motion.sound_id)
        path = motion.path.model_dump(exclude_none=True) if motion.path is not None else None
        if path is not None and motion.mode != "sweep":
            path["mode"] = motion.mode
            if motion.mode == "shuffle":
                path["seed"] = randbits(32)
        if motion.scope == "program":
            program = player.program
            if path is None:
                program.track_motion_defaults.pop(key, None)
            else:
                program.track_motion_defaults[key] = path
            program.save(update_fields=["track_motion_defaults"])
        elif motion.mode == "inherit":
            room.track_motion_overrides.pop(key, None)
        else:
            room.track_motion_overrides[key] = path
        # Let both replicas receive the edit before the same timed sweep starts.
        if motion.scope == "room" or key not in room.track_motion_overrides:
            room.track_motion_starts[key] = timezone.now().timestamp() + 2
        changed = True
    if changed:
        room.enabled = edit.enabled
        room.revision += 1
        room.save(update_fields=[
            "enabled", "revision", "track_positions", "track_motion_overrides", "track_motion_starts",
        ])
        notify_players_changed([player.pk])
    return room_snapshot(player, admin=True, include_private=include_private)


def _find_output(player_id, output_id):
    instance, _, channel = output_id.rpartition(":")
    if not channel.isdigit():
        return None
    try:
        instance = UUID(instance)
    except ValueError:
        return None
    return SpatialSpeaker.objects.filter(
        player_id=player_id, instance_id=instance, channel=int(channel),
    ).select_related("group_leader").first()


def online_channels(player_id, output_id):
    """(instance ID, channels) currently announced for this map speaker, or None."""
    output = _find_output(player_id, output_id)
    if output is None:
        return None
    leader = output.group_leader or output
    channels = list(SpatialSpeaker.objects.filter(
        Q(pk=leader.pk) | Q(group_leader=leader), linked=True,
        last_seen__gte=timezone.now() - PRESENCE_TTL,
    ).order_by("channel").values_list("channel", flat=True))
    return (leader.instance_id, channels) if channels else None


@transaction.atomic
def edit_speakers(player_id, edit, *, include_private=True):
    player = Player.objects.select_for_update().get(pk=player_id)
    room, _ = SpatialRoom.objects.get_or_create(player_id=player_id)
    if edit.revision != room.revision:
        raise LayoutConflict("Another edit was saved. Reload the map to see the latest positions.")
    leaders = {leader.output_id: leader for leader, _ in room_speakers(player_id)}
    requested = edit.group or [edit.ungroup or edit.turn_off or edit.turn_on]
    if len(set(requested)) != len(requested):
        raise InvalidGroup("Pick each speaker only once.")
    if any(output_id not in leaders for output_id in requested):
        raise LayoutConflict("The linked outputs changed. Reload the map.")

    if edit.group is not None:
        leader, *joining = (leaders[output_id] for output_id in edit.group)
        if any(other.instance_id != leader.instance_id for other in joining):
            raise InvalidGroup("Only channels of the same computer and output device can be grouped.")
        # Joining an existing group brings all of its channels, linked or not.
        SpatialSpeaker.objects.filter(
            Q(pk__in=[other.pk for other in joining]) | Q(group_leader__in=joining),
        ).update(group_leader=leader, in_use=leader.in_use)
    elif edit.ungroup is None:
        leader = leaders[requested[0]]
        in_use = edit.turn_on is not None
        if leader.in_use == in_use:
            return room_snapshot(player, admin=True, include_private=include_private)
        SpatialSpeaker.objects.filter(Q(pk=leader.pk) | Q(group_leader=leader)).update(in_use=in_use)
    else:
        leader = leaders[edit.ungroup]
        # Split channels start where the speaker was, ready to be dragged apart.
        if not SpatialSpeaker.objects.filter(group_leader=leader).update(
            group_leader=None, x=leader.x, y=leader.y,
        ):
            raise InvalidGroup("That speaker is a single channel.")
    room.revision += 1
    room.save(update_fields=["revision"])
    # QuerySet.update() skips the model signals that would otherwise notify.
    notify_players_changed([player.pk])
    return room_snapshot(player, admin=True, include_private=include_private)
