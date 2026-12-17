"""The operator policy shared by pages, state, commands and sockets."""

from core.models import Player


def _all_players(user):
    return user.is_superuser or (user.is_staff and user.has_perm("core.change_player"))


def can_operate(user, player):
    return (
        user.is_authenticated and user.is_active
        and (_all_players(user) or player.manager.user_id == user.pk)
    )


def operable_players(user):
    if not user.is_authenticated or not user.is_active:
        return Player.objects.none()
    if _all_players(user):
        return Player.objects.all()
    return Player.objects.filter(manager__user=user)
