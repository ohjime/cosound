from django.urls import include, path

from . import gate, views, views_playing, views_post

app_name = "dashboard"

urlpatterns = [
    path("", views.index, name="index"),
    path("login/", gate.login, name="login"),
    path("login/verify/", gate.verify, name="verify"),
    path("<int:player_id>/login/", gate.login, name="login"),
    path("<int:player_id>/login/verify/", gate.verify, name="verify"),
    path("<int:player_id>/", views_playing.playing, name="player"),
    path("<int:player_id>/state/", views.state, name="state"),
    path("<int:player_id>/post/", views_post.post, name="post"),
    path("<int:player_id>/system/", include("dashboard.urls_system")),
    path("<int:player_id>/playing/", include("dashboard.urls_playing")),
    path("<int:player_id>/library/", include("dashboard.urls_library")),
    path("<int:player_id>/algorithm/", include("dashboard.urls_algorithm")),
    path("<int:player_id>/nfc/", include("dashboard.urls_nfc")),
]
