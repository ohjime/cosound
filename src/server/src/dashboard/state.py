"""Public-to-operators projection. Never serialize a model or a receiver frame."""

import time

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from core.models import Listener, Sound
from core.spatial_room import PRESENCE_TTL, room_snapshot, room_speakers
from receivers.models import ReceiverStatus

from .events import dashboard_version


def sound_card_info(player, sound, *, empty_tags=""):
    """The card and picker use the same guarded artwork route for private sounds."""
    artwork = ""
    if sound.art:
        artwork = (
            reverse("dashboard:library-media", args=[player.pk, sound.pk, "art"])
            if sound.private_player_id else sound.art.url
        )
    return {
        "title": sound.title,
        "artist": sound.artist_name,
        "artwork_url": artwork,
        "tags": " / ".join(tag.name for tag in sound.tags.all()) or empty_tags,
    }


def can_edit_sound(player, sound):
    """A player may change the sounds its manager uploaded."""
    return sound.created_by_id is not None and sound.created_by_id == player.manager.user_id


def edit_info(player, sound):
    if not can_edit_sound(player, sound):
        return {"editable": False}
    # An artist's credit belongs to their profile, not to one sound.
    return {
        "editable": True, "artist_editable": not sound.artist_id,
        "tag_list": [tag.name for tag in sound.tags.all()],
    }


def sound_credits(sound):
    """Only return public attribution fields, never original download links."""
    return [
        {
            "provider": row.provider, "creator": row.creator, "source_url": row.source_url,
            "license": row.license, "license_url": row.license_url, "attribution": row.attribution,
        }
        for row in sound.media_imports.all()
    ]


def _operator_mix(player):
    layers = player.playing.layers
    saved = Listener.objects.filter(user_id=player.manager.user_id, collection=OuterRef("pk"))
    sounds = (
        Sound.objects.for_player(player).select_related("artist").prefetch_related("tags", "media_imports")
        .annotate(saved=Exists(saved)).in_bulk([layer.sound_id for layer in layers])
    )
    mix = []
    for layer in layers:
        sound = sounds.get(layer.sound_id)
        if not sound:
            continue
        public = sound.published and sound.private_player_id is None
        credits = sound_credits(sound)
        mix.append({
            "sound_id": layer.sound_id,
            "gain": layer.sound_gain,
            # What the shared card shows under the artwork (Cosound.as_layers).
            **sound_card_info(player, sound, empty_tags="Unknown"),
            "flavor": sound.flavor or "",
            **({"credits": credits} if credits else {}),
            "published": public,
            "saved": public and sound.saved,
            **edit_info(player, sound),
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


def _receiver_status(player):
    """Count installations, not channels. Both presence and report must be fresh."""
    cutoff = timezone.now() - PRESENCE_TTL
    installations = {}
    for leader, members in room_speakers(player.pk):
        item = installations.setdefault(leader.instance_id, {
            "instance_id": str(leader.instance_id), "name": members[0].name,
            "online": False, "in_use": False, "last_seen": None, "status": None,
        })
        item["in_use"] |= leader.in_use
        for member in members:
            if member.last_seen:
                item["online"] |= member.last_seen >= cutoff
                item["last_seen"] = max(item["last_seen"] or 0, member.last_seen.timestamp())

    reports = ReceiverStatus.objects.filter(
        player=player, instance_id__in=installations,
    ).select_related("receiver").defer("receiver__token_hash", "receiver__token_prefix")
    for report in reports:
        item = installations[report.instance_id]
        receiver = report.receiver
        if receiver:
            if receiver.revoked_at or receiver.player_id != player.pk or receiver.instance_id != report.instance_id:
                continue
            item["name"] = receiver.name
        elif not settings.RECEIVER_LEGACY_TOKENS_ENABLED:
            continue
        if not item["online"] or report.received_at < cutoff:
            item["expired"] = True
            continue
        received = report.received_at.timestamp()
        item["status"] = {
            "verified": receiver is not None, "software_version": report.software_version,
            "revision": str(report.revision) if report.revision else None,
            "assets": report.assets, "audible": report.audible, "received_at": received,
            "expires_at": min(received, item["last_seen"]) + PRESENCE_TTL.total_seconds(),
        }
    return list(installations.values())


def _playing_controls(player):
    return {
        "muted": player.muted,
        "can_resume": player.can_resume,
        "editing_empty": player.playing.editing_empty,
        "mix_transition_seconds": player.mix_transition_seconds,
        "incoming_track_seconds": player.incoming_track_seconds,
    }


def algorithm_enabled(player):
    # A timed override pauses the algorithm but leaves automatic return enabled.
    return player.control_mode == "algorithm" or player.control_hold_until is not None


def build_player_state(player, *, version=None):
    """Call with an authorized Player. Pass the version read before loading it."""
    if version is None:
        version = dashboard_version(player.pk)
        player.refresh_from_db()
    control = {}
    for field in ("control_mode", "control_hold_until"):
        if hasattr(player, field):
            control[field] = getattr(player, field)
    control.update(_playing_controls(player))
    control["algorithm_enabled"] = algorithm_enabled(player)
    return {
        "version": version,
        "player": {"id": player.pk, "name": player.name, **control},
        "mix": _operator_mix(player),
        "sleeping": player.sleeping,
        "playback_sync": {
            key: player.playback_sync.get(key)
            for key in ("revision", "effective_at", "fade_seconds")
        },
        "room": _room(player) | {"receivers": _receiver_status(player)},
        "server_time": time.time(),
    }
