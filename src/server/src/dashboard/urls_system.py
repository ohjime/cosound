from django.urls import path

from . import views_system

urlpatterns = [
    path("", views_system.system, name="system"),
    path("layout/", views_system.layout, name="system-layout"),
    path("speakers/", views_system.speakers, name="system-speakers"),
    path("test/", views_system.test_output, name="system-test"),
    path("revoke/", views_system.revoke, name="system-revoke"),
    path("delete/", views_system.delete_receiver, name="system-delete"),
]
