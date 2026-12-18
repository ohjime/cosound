from django.urls import path

from . import views

urlpatterns = [
    path("media-search/", views.search, name="media-search"),
    path("media-import/", views.import_sound, name="media-import"),
]
