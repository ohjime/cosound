from django.core.cache import cache
from django.db import connections, transaction
from django.utils import timezone

from core.models import Manager, Player, Prediction, Sound, User
from core import models

SpatialRoom = getattr(models, "SpatialRoom", None)
SpatialSpeaker = getattr(models, "SpatialSpeaker", None)
HAS_SPATIAL = SpatialRoom is not None


def seed(room_count=4):
    manager = Manager.objects.create(user=User.objects.create_user(username="sync-bench"), name="Test")
    sounds = Sound.objects.bulk_create(
        [Sound(title=f"Benchmark loop {i:02}", file=f"test/{i:02}.wav", published=True) for i in range(1, 33)]
    )
    ids = [s.pk for s in sounds]
    rooms = []
    for i in range(room_count):
        p = Player.objects.create(manager=manager, name=f"Test room {i+1}")
        p.program.collection.set(ids)
        if HAS_SPATIAL:
            SpatialRoom.objects.create(player=p, enabled=True)
        rooms.append((p.pk, p.token))
    connections.close_all()
    return rooms, ids


def configure(rooms, sounds, count, spatial):
    if HAS_SPATIAL:
        SpatialSpeaker.objects.all().delete()
        SpatialRoom.objects.all().update(enabled=spatial)
    cache.clear()
    with transaction.atomic():
        for pk, _ in rooms:
            p = Player.objects.get(pk=pk)
            p.playing = Prediction()
            for s in sounds[:count]:
                p.playing.add_layer(s, 0.25)
            p.save(update_fields=["playing"])
    connections.close_all()


def change_mix(rooms, gain):
    revisions = {}
    published = timezone.now().timestamp()
    with transaction.atomic():
        for pk, _ in rooms:
            p = Player.objects.get(pk=pk)
            p.playing.layers[0].sound_gain = gain
            p.save(update_fields=["playing"])
            revisions[pk] = p.playback_sync["revision"]
    connections.close_all()
    return published, revisions
