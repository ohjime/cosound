"""Operator room commands. The admin and dashboard share the spatial model."""

import json
from collections import defaultdict
from functools import wraps
from uuid import UUID

from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from pydantic import BaseModel, ConfigDict, Field

from core.models import Player, SpatialRoom, SpatialSpeaker
from core.player_events import notify_players_changed, publish_output_test
from core.spatial_room import (
    PRESENCE_TTL, InvalidGroup, LayoutConflict, LayoutEdit, OutputTest, SpeakerEdit,
    apply_layout, edit_speakers, online_channels, room_snapshot, room_speakers,
)

from receivers.models import ReceiverStatus
from vote.links import vote_url

from .permissions import can_operate
from .views import dashboard_required, render_tab


@dashboard_required
@require_GET
def system(request, player):
    return render_tab(request, player, "system", vote_url=vote_url(request, player))


def _system_api(view):
    gated = dashboard_required(view)

    @wraps(view)
    def checked(request, *args, **kwargs):
        # The page gate can redirect anonymous visitors to sign-in. JSON cannot.
        if not request.user.is_authenticated:
            raise Http404
        try:
            return gated(request, *args, **kwargs)
        except LayoutConflict as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        except InvalidGroup as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except ValueError:
            return JsonResponse({"error": "Invalid room command. Check your inputs."}, status=400)

    return checked


def _lock_player(request, player):
    # Ownership can change between the page gate and acquiring the room lock.
    locked = get_object_or_404(
        Player.objects.select_for_update().select_related("manager").defer("token"), pk=player.pk,
    )
    if not can_operate(request.user, locked):
        raise Http404
    return locked


def _check_revision(player, revision):
    # Layout and speaker edits already do this inside core.spatial_room.
    current = SpatialRoom.objects.filter(player=player).values_list("revision", flat=True).first()
    if revision != (current or 0):
        raise LayoutConflict("Another edit was saved. Reload the map and try again.")


def _assignments(player):
    # Include unplugged channels too. They retain their grouping and switch
    # settings, even though the live map only shows linked members.
    groups = defaultdict(list)
    outputs = SpatialSpeaker.objects.filter(player=player).order_by("channel")
    for output in outputs:
        groups[output.group_leader_id or output.pk].append(output)
    assignments = defaultdict(list)
    group_ids = []
    for leader_id, members in groups.items():
        if len(members) > 1:
            group_ids.extend(m.output_id for m in members if m.pk == leader_id)
        speaker = next((m for m in members if m.linked), members[0])
        channels = " + ".join(
            f"Ch {m.channel + 1}" + ("" if m.linked else " (unlinked)") for m in members
        )
        group = "Group · " if len(members) > 1 else ""
        off = "" if speaker.in_use else " · Off"
        assignments[speaker.instance_id].append(f"{group}{speaker.name} · {channels}{off}")
    return assignments, group_ids


def _receiver_info(receiver, assignments):
    info = {
        "id": receiver.pk,
        "instance_id": str(receiver.instance_id) if receiver.instance_id else None,
        "name": receiver.name,
        "token_prefix": receiver.token_prefix,
        "assignments": assignments[receiver.instance_id],
    }
    # A presence report can change the binding and channels without bumping
    # the layout revision. Confirm exactly the details presented to the user.
    info["confirmation"] = salted_hmac(
        "dashboard.system.revoke", json.dumps(info), algorithm="sha256",
    ).hexdigest()
    return info


def _installations(player, assignments, receivers):
    """Inventory bound devices and stale records, not just linked channels.

    A fresh output, authenticated credential use or status heartbeat is enough
    to block deletion; never infer offline merely from an unplugged channel.
    """
    cutoff = timezone.now() - PRESENCE_TTL
    installations = {}

    def entry(instance, name):
        return installations.setdefault(instance, {
            "instance_id": str(instance), "name": name, "online": False,
            "assignments": assignments[instance], "credentials": [],
        })

    for output in SpatialSpeaker.objects.filter(player=player).order_by("pk"):
        item = entry(output.instance_id, output.name)
        item["online"] |= bool(output.last_seen and output.last_seen >= cutoff)
    for receiver in receivers:
        if receiver.revoked_at or receiver.instance_id is None:
            continue
        item = entry(receiver.instance_id, receiver.name)
        item["name"] = receiver.name
        item["credentials"].append({
            "id": receiver.pk, "name": receiver.name, "token_prefix": receiver.token_prefix,
        })
        item["online"] |= bool(receiver.last_seen_at and receiver.last_seen_at >= cutoff)
    for report in ReceiverStatus.objects.filter(player=player).only("instance_id", "received_at"):
        item = entry(report.instance_id, "Receiver " + str(report.instance_id)[:8])
        item["online"] |= report.received_at >= cutoff
    for item in installations.values():
        item["confirmation"] = salted_hmac(
            "dashboard.system.delete-receiver", json.dumps(item), algorithm="sha256",
        ).hexdigest()
    return list(installations.values())


@_system_api
@require_http_methods(["GET", "POST"])
@transaction.atomic
def layout(request, player):
    if request.method == "GET":
        snapshot = room_snapshot(player, admin=True)
        assignments, snapshot["groups"] = _assignments(player)
        receivers = list(player.receivers.filter(revoked_at=None).defer("token_hash").order_by("pk"))
        snapshot["receivers"] = [_receiver_info(r, assignments) for r in receivers]
        snapshot["installations"] = _installations(player, assignments, receivers)
        return JsonResponse(snapshot)

    edit = LayoutEdit.model_validate_json(request.body)
    if edit.motion and edit.motion.scope != "room":
        return JsonResponse({"error": "Only room motion can be edited here."}, status=403)
    _lock_player(request, player)
    return JsonResponse(apply_layout(player.pk, edit))


@_system_api
@require_POST
@transaction.atomic
def speakers(request, player):
    edit = SpeakerEdit.model_validate_json(request.body)
    _lock_player(request, player)
    return JsonResponse(edit_speakers(player.pk, edit))


class RoomTest(OutputTest):
    revision: int = Field(ge=0)


@_system_api
@require_POST
@transaction.atomic
def test_output(request, player):
    edit = RoomTest.model_validate_json(request.body)
    player = _lock_player(request, player)
    if player.playing.paused:
        raise LayoutConflict("Resume playback before testing a speaker.")
    if player.muted:
        raise LayoutConflict("Unmute the player in PLAYING before testing a speaker.")
    _check_revision(player, edit.revision)
    if not any(leader.output_id == edit.id for leader, _ in room_speakers(player.pk)):
        raise LayoutConflict("The linked outputs changed. Reload the map.")
    found = online_channels(player.pk, edit.id)
    if found is None:
        raise LayoutConflict("That speaker is offline. Wait for it to show online and try again.")
    instance_id, channels = found
    if not publish_output_test(player.pk, instance_id, channels):
        return JsonResponse({"error": "Could not reach the receivers. Try again shortly."}, status=503)
    return JsonResponse({"id": edit.id, "channels": channels})


class RevokeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receiver_id: int = Field(gt=0, lt=2**63)
    revision: int = Field(ge=0)
    confirmation: str = Field(pattern="^[a-f0-9]{64}$")


@_system_api
@require_POST
@transaction.atomic
def revoke(request, player):
    edit = RevokeEdit.model_validate_json(request.body)
    # Match the lock order in app.api.report_spatial_presence.
    receiver = get_object_or_404(
        player.receivers.select_for_update().defer("token_hash"), pk=edit.receiver_id,
    )
    _lock_player(request, player)
    _check_revision(player, edit.revision)
    assignments, _ = _assignments(player)
    expected = _receiver_info(receiver, assignments)["confirmation"]
    if receiver.revoked_at or not constant_time_compare(expected, edit.confirmation):
        raise LayoutConflict("Receiver details changed. Review its assignments again.")
    receiver.revoke()
    return JsonResponse({"revoked": receiver.pk})


class DeleteReceiverEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    instance_id: UUID
    revision: int = Field(ge=0)
    confirmation: str = Field(pattern="^[a-f0-9]{64}$")


@_system_api
@require_POST
@transaction.atomic
def delete_receiver(request, player):
    edit = DeleteReceiverEdit.model_validate_json(request.body)
    # Presence and authenticated telemetry acquire the credential before the
    # room. Lock all active credentials, including unbound ones that could
    # bind to this installation during the command, in that same order.
    receivers = list(player.receivers.filter(revoked_at=None).select_for_update()
                     .defer("token_hash").order_by("pk"))
    player = _lock_player(request, player)
    if set(player.receivers.filter(revoked_at=None).values_list("pk", flat=True)) != {
        r.pk for r in receivers
    }:
        raise LayoutConflict("The receiver inventory changed. Reopen and try again.")
    _check_revision(player, edit.revision)
    assignments, _ = _assignments(player)
    info = next((item for item in _installations(player, assignments, receivers)
                 if item["instance_id"] == str(edit.instance_id)), None)
    if info is None:
        raise LayoutConflict("That receiver is no longer listed.")
    if info["online"]:
        raise LayoutConflict("That receiver has checked in recently. Only offline receivers can be deleted.")
    if not constant_time_compare(info["confirmation"], edit.confirmation):
        raise LayoutConflict("Receiver details changed. Review its assignments again.")

    outputs = SpatialSpeaker.objects.filter(player=player, instance_id=edit.instance_id)
    if SpatialSpeaker.objects.filter(group_leader__in=outputs).exclude(
        player=player, instance_id=edit.instance_id,
    ).exists():
        raise LayoutConflict("That receiver has unexpected cross-device assignments.")

    # Retain revoked credential rows as security tombstones, like revoke().
    # This invalidates only this installation, never the printed vote link.
    player.receivers.filter(revoked_at=None, instance_id=edit.instance_id).update(revoked_at=timezone.now())
    ReceiverStatus.objects.filter(player=player, instance_id=edit.instance_id).delete()
    outputs.delete()
    delays = dict(player.output_delays_ms)
    if str(edit.instance_id) in delays:
        delays.pop(str(edit.instance_id))
        Player.objects.filter(pk=player.pk).update(output_delays_ms=delays)
    room, _ = SpatialRoom.objects.get_or_create(player=player)
    room.revision += 1
    room.save(update_fields=["revision"])
    notify_players_changed([player.pk])
    return JsonResponse({"deleted": str(edit.instance_id), "revision": room.revision})
