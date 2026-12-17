from django.urls import path

from . import views_library

urlpatterns = [
    path("", views_library.library, name="library"),
]
