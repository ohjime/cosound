"""Shared dashboard gate and shell. Tab-specific endpoints live in views_<tab>."""

from functools import wraps

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from core.models import Player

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
            # The site's /login/ only serves a modal to HTMX requests.
            url = reverse("dashboard:login", query={"next": player_id or ""})
            response = redirect(url)
            if request.htmx:
                response["HX-Redirect"] = url
                response.status_code = 200
            return response
        if player_id is None:
            return view(request, **kwargs)
        request.dashboard_version = dashboard_version(player_id)
        player = get_object_or_404(
            Player.objects.select_related("manager", "program__post").defer("token"),
            pk=player_id,
        )
        if not can_operate(request.user, player):
            raise Http404
        return view(request, player, **kwargs)
    return checked


@never_cache
@require_GET
def login(request):
    if not settings.OPERATOR_DASHBOARD_ENABLED:
        raise Http404
    if request.user.is_authenticated:
        target = request.GET.get("next", "")
        if target.isascii() and target.isdecimal():
            return redirect("dashboard:player", player_id=target)
        return redirect("dashboard:index")
    return render(request, "dashboard/login.html")


@dashboard_required
@require_GET
def index(request):
    players = operable_players(request.user).only("pk", "name").order_by("name", "pk")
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
        tabs=("system", "playing", "library"),
    )
    return render(request, "dashboard/player.html", context)
