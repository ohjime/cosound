"""Untrusted receiver telemetry. No playback commands travel in this direction."""

import asyncio
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID

from channels.db import database_sync_to_async
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from core.models import Player
from core.spatial_room import PRESENCE_TTL
from dashboard.events import notify_dashboard
from receivers.models import Receiver, ReceiverStatus

MAX_STATUS_BYTES = 8192
MAX_REPORTS_PER_SECOND = 4
NOTIFY_INTERVAL = 0.5
SoundID = Annotated[int, Field(gt=0, lt=2**53)]
Identifier = Annotated[UUID, Field(strict=False)]
# Never persist exception text, file names, URLs or credentials as diagnostics.
SAFE_ERRORS = {
    "manifest unavailable", "missing from manifest", "download failed",
    "conditioning failed", "audio load failed",
}


class Asset(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sound_id: SoundID
    state: Literal["downloading", "conditioning", "ready", "failed"]
    error: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def check_error(self):
        if self.error is not None:
            if self.state != "failed":
                raise ValueError("Only failed assets have an error")
            if self.error not in SAFE_ERRORS:
                self.error = "preparation failed"
        return self


class Report(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    type: Literal["player.receiver_status"]
    schema_version: int = Field(ge=1, le=1)
    instance_id: Identifier
    software_version: str = Field(
        max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,30}([.+][A-Za-z0-9_-]{1,31})*$",
    )
    revision: Identifier | None
    assets: list[Asset] = Field(max_length=128)
    audible: list[SoundID] = Field(max_length=128)
    sent_at: float = Field(ge=0, lt=253402300800, allow_inf_nan=False)

    @model_validator(mode="after")
    def unique_sounds(self):
        # Outgoing tracks can still be audible during a fade.
        if len({a.sound_id for a in self.assets}) != len(self.assets) or len(set(self.audible)) != len(self.audible):
            raise ValueError("Duplicate sound ID")
        return self


def parse_status(frame):
    try:
        return Report.model_validate(frame)
    except ValidationError:
        return None


@database_sync_to_async
@transaction.atomic
def record_status(player, receiver, report):
    """Return whether the dashboard changed. None means the credential expired."""
    if receiver is not None:
        # Share the row lock with /spatial/presence. Either can arrive first.
        receiver = Receiver.objects.select_for_update().filter(
            pk=receiver.pk, token_hash=receiver.token_hash, player=player, revoked_at=None,
        ).first()
        if receiver is None:
            return None
        if receiver.instance_id is None:
            receiver.instance_id = report.instance_id
            receiver.save(update_fields=["instance_id"])
        elif receiver.instance_id != report.instance_id:
            return False
    else:
        # Serialize rotation, allowing a concurrent credentialed status insert
        # to complete its FK check even while we wait for the same status row.
        token = Player.objects.select_for_update(no_key=True).filter(
            pk=player.pk,
        ).values_list("token", flat=True).first()
        if not settings.RECEIVER_LEGACY_TOKENS_ENABLED or not token or not compare_digest(token, player.token):
            return None
        # A shared vote key cannot speak for a bound receiver.
        if Receiver.objects.filter(player=player, instance_id=report.instance_id, revoked_at=None).exists():
            return False

    now = timezone.now()
    fields = {
        "receiver_id": receiver.pk if receiver else None,
        "software_version": report.software_version,
        "revision": report.revision,
        "assets": [asset.model_dump(exclude_none=True) for asset in report.assets],
        "audible": report.audible,
    }
    stamps = {"received_at": now, "sent_at": report.sent_at}
    row, created = ReceiverStatus.objects.select_for_update().get_or_create(
        player=player, instance_id=report.instance_id, defaults={**fields, **stamps},
    )
    if created:
        # Bound retained data as installations change, without a cleanup job.
        ReceiverStatus.objects.filter(player=player, received_at__lt=now - PRESENCE_TTL).delete()
        return True
    if receiver is None and row.receiver_id is not None and row.receiver.revoked_at is None:
        return False
    changed = row.received_at < now - PRESENCE_TTL or any(
        getattr(row, key) != value for key, value in fields.items()
    )
    # A heartbeat extends freshness even when nothing needs to be published.
    ReceiverStatus.objects.filter(pk=row.pk).update(**stamps, **(fields if changed else {}))
    return changed


_pending = {}


def notify_status_changed(player_id):
    """Coalesce committed changes across sockets on this ASGI loop, including the last one."""
    key = (asyncio.get_running_loop(), player_id)
    if key in _pending:
        return

    async def publish():
        try:
            await asyncio.sleep(NOTIFY_INTERVAL)
        finally:
            del _pending[key]
        await database_sync_to_async(notify_dashboard)(player_id, "receiver_status")

    _pending[key] = asyncio.create_task(publish())
