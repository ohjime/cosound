"""Operator room commands. The admin and dashboard share the spatial model."""

import json
from collections import defaultdict
from functools import wraps

from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from pydantic import BaseModel, ConfigDict, Field

from core.models import Player, SpatialRoom, SpatialSpeaker
from core.player_events import publish_output_test
from core.spatial_room import (
    InvalidGroup, LayoutConflict, LayoutEdit, OutputTest, SpeakerEdit,
    apply_layout, edit_speakers, online_channels, room_snapshot, room_speakers,
)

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


@_system_api
@require_http_methods(["GET", "POST"])
@transaction.atomic
def layout(request, player):
    if request.method == "GET":
        snapshot = room_snapshot(player, admin=True)
        assignments, snapshot["groups"] = _assignments(player)
        snapshot["receivers"] = [
            _receiver_info(r, assignments)
            for r in player.receivers.filter(revoked_at=None).defer("token_hash").order_by("pk")
        ]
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
