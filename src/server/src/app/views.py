from django.http import HttpResponse
from django.shortcuts import render

from core.models import Listener
from explore.renderer import get_explore_context
from library.models import SoundMix
from library.utils import get_empty_layer
from core.utils import get_artist


def example_card_page(request):
    return render(request, "example/example_card.html")


def example_card_initial(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(
        request,
        "example/example_card.html#initial",
    )


def example_card_swap_figure(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(
        request,
        "example/example_card.html#new-figure",
    )


def example_card_swap_body(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(
        request,
        "example/example_card.html#new-body",
    )


def example_card_swap_header(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(
        request,
        "example/example_card.html#new-header",
    )


def example_card_swap_multiple(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(
        request,
        "example/example_card.html#new-multiple",
    )


def _home_tab(request):
    tab = request.GET.get("tab")
    return tab if tab in {"about", "library"} else "explore"


def home_page(request):
    return render(request, "app/home.html", {"home_tab": _home_tab(request)})


def home_initial(request):
    if not request.htmx:
        return HttpResponse("Request Denied.")
    tab = _home_tab(request)
    # The long About article should fade rather than scale around its midpoint.
    entrance = "motion-safe:motion-preset-fade" if tab == "about" else "motion-safe:motion-preset-expand"
    context = {"home_tab": tab, "home_intro_motion": entrance}
    if tab == "library":
        context.update(_library_context(request.user))
    elif tab == "explore":
        context.update(get_explore_context(request.user))
    return render(request, "app/home.html#initial", context)


def home_tab_library(request):
    """Render the LIBRARY tab over a fresh empty layer.

    A signed-in artist also gets Create on that empty layer: the mix is mounted
    with `allow_create`, and a new sound is credited to their Artist name until
    they type another. Everyone else gets the plain library.
    """
    if not request.htmx:
        return HttpResponse("Request Denied.")

    return render(request, "app/home.html#tab_library", _library_context(request.user))


def _library_context(user):
    liked_sound_count = 0
    saved_mix_count = 0
    if user.is_authenticated:
        listener = Listener.objects.filter(user=user).first()
        if listener is not None:
            liked_sound_count = listener.collection.visible_to(user).count()
        saved_mix_count = SoundMix.in_library().filter(creator=user).count()

    return {
        "sounds": [get_empty_layer()],
        "liked_sound_count": liked_sound_count,
        "saved_mix_count": saved_mix_count,
        "artist": get_artist(user),
    }


def home_tab_about(request):
    """The ABOUT tab's body: the static cosound write-up (no context needed)."""
    if not request.htmx:
        return HttpResponse("Request Denied.")
    return render(request, "app/home.html#tab_about")
