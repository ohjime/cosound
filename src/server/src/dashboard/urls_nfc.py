from django.urls import path

from . import views_nfc

urlpatterns = [
    path("", views_nfc.nfc, name="nfc"),
    path("preview/", views_nfc.preview, name="nfc-preview"),
    path("download/<str:format>/", views_nfc.download, name="nfc-download"),
]
