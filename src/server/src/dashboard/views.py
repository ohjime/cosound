"""Shared dashboard gate and shell. Tab-specific endpoints live in views_<tab>."""

from functools import wraps

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.models import Player

from . import gate
from .events import dashboard_version
from .permissions import can_operate, operable_players
from .state import build_player_state


def dashboard_required(view):
    """Check the flag before login. Inject the authorized player on detail routes."""
    @never_cache
    @wraps(view)
    def checked(request, player_id=None, **kwargs):
        if not settings.OPERATOR_DASHBOARD_ENABLED:
            raise Http404
        if not request.user.is_authenticated:
            return gate.page(request, player_id)
        if player_id is None:
            return view(request, **kwargs)
        gate.validate_player_id(player_id)
        request.dashboard_version = dashboard_version(player_id)
        player = get_object_or_404(
            Player.objects.select_related("manager", "program__post").defer("token"),
            pk=player_id,
        )
        if not can_operate(request.user, player):
            return gate.page(request, player_id)
        return view(request, player, **kwargs)
    return checked


@dashboard_required
@require_GET
def index(request):
    players = operable_players(request.user).only("pk", "name").order_by("name", "pk")
    if not players:
        return gate.page(request)
    return render(request, "dashboard/index.html", {"players": players})


@dashboard_required
@require_GET
def state(request, player):
    return JsonResponse(build_player_state(player, version=request.dashboard_version))


def render_tab(request, player, tab, **context):
    """HTMX replaces just the panel. A regular visit always gets the full shell."""
    context.update(player=player, tab=tab, tab_template=f"dashboard/{tab}.html")
    if request.htmx:
        return render(request, "dashboard/panel.html", context)
    context.update(
        snapshot=build_player_state(player, version=request.dashboard_version),
        socket_url=reverse("dashboard-socket", urlconf="dashboard.routing", kwargs={"player_id": player.pk}),
        tabs=("system", "playing", "library", "algorithm", "nfc"),
    )
    return render(request, "dashboard/player.html", context)
