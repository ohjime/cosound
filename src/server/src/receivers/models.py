import hashlib
import secrets

from django.db import models
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.player_events import notify_players_changed


def token_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class Receiver(models.Model):
    player = models.ForeignKey("core.Player", related_name="receivers", on_delete=models.CASCADE)
    name = models.CharField(max_length=80)
    instance_id = models.UUIDField(null=True, blank=True, editable=False)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    token_prefix = models.CharField(max_length=8, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(null=True, editable=False)
    revoked_at = models.DateTimeField(null=True, editable=False)

    def __str__(self):
        return f"{self.name} ({self.token_prefix}…)"

    @classmethod
    @sensitive_variables("token")
    def provision(cls, *, player, name):
        token = secrets.token_urlsafe(32)
        receiver = cls.objects.create(
            player=player, name=name, token_hash=token_digest(token), token_prefix=token[:8],
        )
        return receiver, token

    def mark_seen(self):
        self.last_seen_at = timezone.now()
        return Receiver.objects.filter(
            pk=self.pk, player_id=self.player_id, token_hash=self.token_hash, revoked_at=None,
        ).update(last_seen_at=self.last_seen_at)

    def revoke(self):
        now = timezone.now()
        if Receiver.objects.filter(pk=self.pk, revoked_at=None).update(revoked_at=now):
            self.revoked_at = now
            # Existing sockets recheck on invalidations and also on a timer
            # in case the notification transport is unavailable.
            notify_players_changed([self.player_id])


class LegacyTokenUse(models.Model):
    player = models.OneToOneField(
        "core.Player", related_name="legacy_token_use", primary_key=True, on_delete=models.CASCADE,
    )
    last_used_at = models.DateTimeField(auto_now=True)

    @classmethod
    def record(cls, player):
        # A single upsert even when several old installations check in at once.
        cls.objects.bulk_create(
            [cls(player=player)], update_conflicts=True,
            update_fields=["last_used_at"], unique_fields=["player"],
        )


class ReceiverStatus(models.Model):
    """Latest report for an installation. Only credentialed reports have a receiver."""

    player = models.ForeignKey("core.Player", on_delete=models.CASCADE)
    instance_id = models.UUIDField()
    receiver = models.ForeignKey(Receiver, null=True, on_delete=models.CASCADE)
    software_version = models.CharField(max_length=64)
    revision = models.UUIDField(null=True)
    assets = models.JSONField()
    audible = models.JSONField()
    sent_at = models.FloatField()
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("player", "instance_id"), name="unique_receiver_status"),
        ]
