"""Room-admin control for a short, explicit two-receiver calibration."""
import json
import math
import time

from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponseNotAllowed, JsonResponse

from core.models import Player
from core.player_events import notify_players_changed, publish_calibration
from core.spatial_room import online_channels, room_snapshot

SALT = "cosound.room.calibration.v1"
MAX_DELAY_MS = 150


def room_calibration(request, player):
    online = [s for s in room_snapshot(player, admin=True)["speakers"] if s["online"] and s["in_use"]]
    if request.method == "GET":
        return JsonResponse({"speakers": [{"id": s["id"], "name": s["name"]} for s in online]})
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
        action = data.get("action")
        if action == "play":
            ids = data.get("outputs")
            available = {s["id"] for s in online}
            if not isinstance(ids, list) or len(ids) != 2 or any(type(i) is not str or i not in available for i in ids):
                return JsonResponse({"error": "Select two online speakers."}, status=400)
            endpoints = [online_channels(player.pk, i) for i in ids]
            if not all(endpoints) or endpoints[0][0] == endpoints[1][0]:
                return JsonResponse({"error": "Select two different receiver devices."}, status=400)
            instances = [str(endpoint[0]) for endpoint in endpoints]
            offsets = [float(player.output_delays_ms.get(i, 0)) for i in instances]
            # AB, BA, AB, BA. Pair gaps alternate to make false matches less likely.
            cursor = 0
            start = time.time() + 3
            plan = []
            for pair, gap in enumerate((800, 1100, 800, 1100)):
                first = pair % 2
                for index, when in ((first, cursor), (1 - first, cursor + gap)):
                    plan.append({"receiver": index, "when_ms": when})
                cursor += gap + 500
            if not cache.add(f"room-speaker-calibration:{player.pk}", 1, timeout=9):
                return JsonResponse({"error": "A calibration is already playing. Try again in a few seconds."}, status=429)
            if not publish_calibration(player.pk, [
                {"instance_id": instances[i], "channels": endpoints[i][1],
                 "times": [start + p["when_ms"] / 1000 for p in plan if p["receiver"] == i]}
                for i in range(2)
            ]):
                return JsonResponse({"error": "Calibration could not reach the receivers."}, status=503)
            ticket = signing.dumps([player.pk, str(request.user.pk), instances, offsets], salt=SALT)
            return JsonResponse({"plan": plan, "duration_ms": 3000 + cursor + 600, "ticket": ticket})
        if action == "save":
            pid, uid, instances, old = signing.loads(data.get("ticket", ""), salt=SALT, max_age=180)
            delta = data.get("relative_ms")
            if (pid != player.pk or uid != str(request.user.pk) or type(delta) not in (int, float)
                    or not math.isfinite(delta) or abs(delta) > MAX_DELAY_MS):
                raise ValueError
            with transaction.atomic():
                locked = Player.objects.select_for_update().get(pk=player.pk)
                current = dict(locked.output_delays_ms)
                if [float(current.get(i, 0)) for i in instances] != old:
                    return JsonResponse({"error": "The delays changed. Run calibration again."}, status=409)
                # Delta is measured arrival of receiver 1 minus receiver 0,
                # including their existing corrections. Remove those first.
                raw = delta - (old[1] - old[0])
                new = [round(max(0, raw), 2), round(max(0, -raw), 2)]
                if max(new) > MAX_DELAY_MS:
                    raise ValueError
                current.update(zip(instances, new, strict=True))
                locked.output_delays_ms = current
                locked.save(update_fields=["output_delays_ms"])
                notify_players_changed([player.pk])
            return JsonResponse({"delays_ms": new})
    except (ValueError, TypeError, OverflowError, signing.BadSignature):
        pass
    return JsonResponse({"error": "Invalid calibration request or result. Try again."}, status=400)
