"""The operator policy shared by pages, state, commands and sockets.

A player is operated only by the user who manages it (``player.manager.user``),
signed in by email code. Staff and superusers get no implicit access here; they
keep the Django admin. To allow more operators per player, change only this
module.
"""

from core.models import Player


def can_operate(user, player):
    return bool(
        user.is_authenticated and user.is_active
        and player.manager.user_id == user.pk
    )


def operable_players(user):
    if not user.is_authenticated or not user.is_active:
        return Player.objects.none()
    return Player.objects.filter(manager__user=user)
