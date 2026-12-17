"""Sounds the venue receiver can fetch for this player."""


def eligible_sounds(player):
    """Keep operator choices and command validation aligned with the manifest."""
    return player.program.collection.published()
