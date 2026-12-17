from django.urls import path

from . import views_system

urlpatterns = [
    path("", views_system.system, name="system"),
]
