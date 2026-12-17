"""Sounds the venue receiver can fetch for this player."""

from django.db.models import Q


def eligible_sounds(player):
    """Operator additions need no membership in a (possibly shared) program.

    The subquery keeps the outer query lockable by PLAYING commands. Joining
    the collection directly would require an outer join for private singles.
    """
    from core.models import Sound

    return Sound.objects.filter(
        Q(pk__in=player.program.collection.published()) | Q(private_player=player)
    )


def private_exclusions(player, sound_ids, *, include_private):
    """Redact private IDs even in old JSON timelines and room positions.

    Ordinary stale/missing IDs keep their existing fade-out & layout behavior.
    """
    from core.models import Sound

    private = Sound.objects.using(player._state.db).filter(
        pk__in=sound_ids, private_player__isnull=False,
    )
    if include_private:
        private = private.exclude(private_player=player)
    return set(private.values_list("pk", flat=True))


def previous_layers(player):
    """Read only well-formed IDs from the old JSON timeline before scoping."""
    layers = player.playback_sync.get("previous_layers")
    if not isinstance(layers, list):
        return []
    return [
        layer for layer in layers
        if isinstance(layer, dict) and type(layer.get("sound_id")) is int and 0 < layer["sound_id"] < 2**63
    ]
