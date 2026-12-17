from django.views.decorators.http import require_GET

from .views import dashboard_required, render_tab


@dashboard_required
@require_GET
def system(request, player):
    return render_tab(request, player, "system")
