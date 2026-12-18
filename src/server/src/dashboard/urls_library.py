from django.urls import include, path

from . import views_library

urlpatterns = [
    path("", views_library.library, name="library"),
    path("", include("media_search.urls")),
    path("create/", views_library.create, name="library-create"),
    path("sounds/<int:sound_id>/", views_library.detail, name="library-sound"),
    path("sounds/<int:sound_id>/edit/", views_library.edit, name="library-edit"),
    path("sounds/<int:sound_id>/<str:kind>/", views_library.media, name="library-media"),
]
