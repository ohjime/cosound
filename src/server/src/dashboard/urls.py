from django.urls import include, path

from . import views, views_playing

app_name = "dashboard"

urlpatterns = [
    path("", views.index, name="index"),
    path("login/", views.login, name="login"),
    path("<int:player_id>/", views_playing.playing, name="player"),
    path("<int:player_id>/state/", views.state, name="state"),
    path("<int:player_id>/system/", include("dashboard.urls_system")),
    path("<int:player_id>/playing/", include("dashboard.urls_playing")),
    path("<int:player_id>/library/", include("dashboard.urls_library")),
]
