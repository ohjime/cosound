from django.urls import path

from . import views_playing

urlpatterns = [
    path("", views_playing.playing, name="playing"),
    path("discussion/", views_playing.discussion, name="discussion"),
    *[
        path(f"{action}/", views_playing.command, {"action": action}, name=action)
        for action in (
            "algorithm", "extend", "take-control", "return-to-algorithm", "gain", "gains", "add", "remove",
            "stop", "resume", "wake", "sleep", "off", "mute", "save-mix", "load-mix",
        )
    ],
]
