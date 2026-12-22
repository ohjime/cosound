from django.urls import path

from . import views_algorithm

urlpatterns = [
    path("", views_algorithm.algorithm_settings, name="algorithm-settings"),
]
