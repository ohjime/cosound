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
MAX_DELAY_MS = 250
LEGACY_MAX_DELAY_MS = 150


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
        if action in ("play", "walk_play") and player.playing.paused:
            return JsonResponse({"error": "Resume playback before calibrating speakers."}, status=409)
        if action in ("walk_start", "walk_play", "walk_finish", "walk_save"):
            return walk_calibration(data, player, request.user, {s["id"] for s in online})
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
                    or not math.isfinite(delta) or abs(delta) > LEGACY_MAX_DELAY_MS):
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
                if max(new) > LEGACY_MAX_DELAY_MS:
                    raise ValueError
                current.update(zip(instances, new, strict=True))
                locked.output_delays_ms = current
                locked.save(update_fields=["output_delays_ms"])
                notify_players_changed([player.pk])
            return JsonResponse({"delays_ms": new})
    except signing.SignatureExpired:
        return JsonResponse({"error": "Calibration expired. Start a new walk."}, status=400)
    except (ValueError, TypeError, OverflowError, signing.BadSignature):
        pass
    return JsonResponse({"error": "Invalid calibration request or result. Try again."}, status=400)


WALK_SALT = SALT + ".walk"
WALK_TTL = 240
PULSES_MS = (0, 480, 1100, 1600, 2300)


def walk_calibration(data, player, user, available):
    """Use one phone sample clock, with a repeat of the first speaker to measure drift."""
    action = data["action"]
    uid = str(user.pk)
    if action == "walk_start":
        ids = data.get("outputs")
        if not isinstance(ids, list) or not 2 <= len(ids) <= 12 or any(
            type(i) is not str or i not in available for i in ids
        ):
            raise ValueError
        endpoints = [online_channels(player.pk, output) for output in ids]
        if not all(endpoints):
            raise ValueError
        instances = [str(endpoint[0]) for endpoint in endpoints]
        if len(set(instances)) != len(instances):
            return JsonResponse({"error": "Group channels of the same device and choose one speaker per receiver."}, status=400)
        old = [float(player.output_delays_ms.get(i, 0)) for i in instances]
        session = signing.dumps([player.pk, uid, ids, instances, old, time.time()], salt=WALK_SALT)
        return JsonResponse({"session": session})

    if action == "walk_save":
        pid, uid, instances, old, delays = apply_ticket(data, player, uid)
        return save_walk(pid, instances, old, delays)

    session = data.get("session", "")
    pid, owner, ids, instances, old, begun = signing.loads(session, salt=WALK_SALT, max_age=WALK_TTL)
    if pid != player.pk or owner != uid:
        raise ValueError
    sequence = ids + ids[:1]
    if action == "walk_play":
        index = data.get("index")
        if type(index) is not int or not 0 <= index < len(sequence):
            raise ValueError
        output = sequence[index]
        endpoint = online_channels(pid, output)
        if output not in available or not endpoint or str(endpoint[0]) != instances[index % len(ids)]:
            return JsonResponse({"error": "This speaker is no longer online. Reconnect it and restart calibration."}, status=409)
        if not cache.add(f"room-speaker-calibration:{pid}", 1, timeout=5.5):
            return JsonResponse({"error": "A chirp test is already running. Retry shortly."}, status=429)
        start = time.time() + 2
        if not publish_calibration(pid, [{
            "instance_id": str(endpoint[0]), "channels": endpoint[1],
            "times": [start + ms / 1000 for ms in PULSES_MS],
        }], quiet=[start - .3, start + 3.1]):
            return JsonResponse({"error": "The receivers did not accept the test."}, status=503)
        ticket = signing.dumps([pid, uid, begun, index, round(start * 1000, 3)], salt=WALK_SALT + ".pulse")
        return JsonResponse({"ticket": ticket, "gaps_ms": PULSES_MS, "wait_ms": 5700})

    if action == "walk_finish":
        measurements = data.get("measurements")
        if not isinstance(measurements, list) or len(measurements) != len(sequence):
            raise ValueError
        centres, starts, spreads = [], [], []
        for index, sample in enumerate(measurements):
            if not isinstance(sample, dict):
                raise ValueError
            record = signing.loads(sample.get("ticket", ""), salt=WALK_SALT + ".pulse", max_age=WALK_TTL)
            sid, who, stamp, step, scheduled = record
            arrivals = sample.get("arrivals")
            if (sid, who, stamp, step) != (pid, uid, begun, index) or not isinstance(arrivals, list) or (
                len(arrivals) != len(PULSES_MS) or arrivals.count(None) > 1 or any(
                    t is not None and (type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t <= WALK_TTL * 1000)
                    for t in arrivals
                )
            ):
                raise ValueError
            if starts and scheduled - starts[-1] < 4000:
                return JsonResponse({"error": "Two tests overlapped. Start a new walk; wait for each test to finish."}, status=400)
            residuals = sorted(
                observed - scheduled - gap for observed, gap in zip(arrivals, PULSES_MS, strict=True)
                if observed is not None
            )
            # Reject jitter even after dropping one missing pulse in the browser.
            spread = residuals[-1] - residuals[0]
            if spread > 10:
                return JsonResponse({"error": f"Chirps at stop {index + 1} varied by {spread:.1f} ms. Repeat the walk."}, status=400)
            starts.append(scheduled)
            centres.append(sum(residuals[1:-1]) / (len(residuals) - 2))
            spreads.append(round(spread, 1))
        duration = starts[-1] - starts[0]
        drift = centres[-1] - centres[0]
        if abs(drift) > min(45, 6 + duration * .00025):
            return JsonResponse({"error": "The repeat at the first speaker did not agree. Keep the phone close and retry."}, status=400)
        raw = [
            measured - centres[0] - drift * (scheduled - starts[0]) / duration - previous
            for measured, scheduled, previous in zip(centres[:-1], starts[:-1], old, strict=True)
        ]
        delays = [round(max(raw) - r, 2) for r in raw]
        if max(delays) > MAX_DELAY_MS:
            return JsonResponse({"error": f"The measured speaker gap was {max(delays):.0f} ms, above the {MAX_DELAY_MS} ms correction limit. No delays were saved."}, status=400)
        ticket = signing.dumps([pid, uid, instances, old, delays], salt=WALK_SALT + ".save")
        return JsonResponse({"ticket": ticket, "delays_ms": delays, "spreads_ms": spreads})

    raise ValueError


def apply_ticket(data, player, uid):
    sid, who, instances, old, delays = signing.loads(data.get("ticket", ""), salt=WALK_SALT + ".save", max_age=180)
    if sid != player.pk or who != uid:
        raise ValueError
    return sid, uid, instances, old, delays


def save_walk(pid, instances, old, delays):
    with transaction.atomic():
        locked = Player.objects.select_for_update().get(pk=pid)
        current = dict(locked.output_delays_ms)
        if [float(current.get(i, 0)) for i in instances] != old:
            return JsonResponse({"error": "Another calibration changed these delays. Start again."}, status=409)
        current.update(zip(instances, delays, strict=True))
        locked.output_delays_ms = current
        locked.save(update_fields=["output_delays_ms"])
        notify_players_changed([pid])
    return JsonResponse({"delays_ms": delays})
