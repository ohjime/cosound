from django.urls import path

from . import views_playing

urlpatterns = [
    path("", views_playing.playing, name="playing"),
    path("discussion/", views_playing.discussion, name="discussion"),
]
