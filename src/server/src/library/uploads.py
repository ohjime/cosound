"""Shared card maker for artist and private player uploads."""

import logging
from contextlib import contextmanager

from django.core.exceptions import ValidationError

from core.audio import bake_sound
from core.models import Sound

logger = logging.getLogger(__name__)


class UploadUnavailable(Exception):
    pass


@contextmanager
def prepared_sound(data, **credit):
    """Bake and store before taking any row locks. Caller commits the row.

    New keys belong to this upload alone. Discard them on a failed write,
    including a stale player revision discovered after the bake.
    """
    try:
        baked = bake_sound(
            data["file"], trim_start=data["trim_start"], trim_end=data["trim_end"],
            loop_crossfade=data["loop_crossfade"], loudness=data["loudness"],
            target=data["loudness_target"],
        )
    except (OSError, RuntimeError, ValueError) as error:
        raise ValidationError("Your sound could not be prepared. Try another file.") from error

    with baked.content:
        sound = Sound(
            **credit, title=data["title"], flavor=data["flavor"], published=False,
            seamless=True, duration=baked.duration, trim_start=baked.trim_start,
            trim_end=baked.trim_end, loop_crossfade=baked.loop_crossfade,
            loudness_lufs=baked.loudness_lufs, loudness_gain_db=baked.loudness_gain_db,
        )
        try:
            try:
                sound.file.save(baked.content.name, baked.content, save=False)
                if data["art"]:
                    sound.art.save(data["art"].name, data["art"], save=False)
            except Exception as error:
                raise UploadUnavailable("Storage unavailable. Please retry.") from error
            yield sound
        except Exception:
            for field in (sound.file, sound.art):
                if field:
                    try:
                        field.storage.delete(field.name)
                    except Exception:
                        logger.warning("Could not discard uncommitted upload %s", field.name)
            raise
