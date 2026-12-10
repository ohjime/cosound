from django.urls import path

from site_help.views import index

app_name = "site_help"

urlpatterns = [path("", index, name="index")]
