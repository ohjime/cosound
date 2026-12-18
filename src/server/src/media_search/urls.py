from django.urls import path

from . import views

urlpatterns = [
    path("media-search/", views.search, name="media-search"),
    path("media-search/openverse/<uuid:provider_id>/", views.thumbnail, name="media-thumbnail"),
    path("media-import/", views.import_sound, name="media-import"),
]
