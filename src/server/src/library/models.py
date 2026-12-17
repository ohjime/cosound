from typing import List

from django.db import models as DjangoDB

from core.models import User, Cosound, Listener


class SoundMix(DjangoDB.Model):
    creator = DjangoDB.ForeignKey(User, on_delete=DjangoDB.CASCADE)
    cosound = DjangoDB.ForeignKey(Cosound, on_delete=DjangoDB.CASCADE)
    title = DjangoDB.CharField(max_length=255, blank=True, default="")
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    @classmethod
    def in_library(cls):
        """Keep operator mixes, including their titles, in the player dashboard."""
        return cls.objects.exclude(cosound__layers__private_player__isnull=False)

    @classmethod
    def collect(cls, listener: Listener, recent: int = 4) -> List["SoundMix"]:
        return list(
            cls.in_library().filter(creator=listener.user)
            .select_related("cosound")
            .order_by("-created_at")[:recent]
        )
