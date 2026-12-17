from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_GET

from core.discussion import build_discussion_context
from .views import dashboard_required, render_tab


def _discussion(request, player):
    return build_discussion_context(
        player.program.post, request.user, request.GET.get("page", 1),
        discussion_url=reverse("dashboard:discussion", kwargs={"player_id": player.pk}),
        comment_url="", dom_id="dashboard-discussion",
    )


@dashboard_required
@require_GET
def playing(request, player):
    return render_tab(request, player, "playing", **_discussion(request, player))


@dashboard_required
@require_GET
def discussion(request, player):
    return render(request, "dashboard/discussion.html", _discussion(request, player))
