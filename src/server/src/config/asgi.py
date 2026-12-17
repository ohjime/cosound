import os
from channels.routing import ProtocolTypeRouter, URLRouter
from django.core.asgi import get_asgi_application
from django.urls import path
from config.manifest_queue import ManifestQueue

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django_application = get_asgi_application()

# Import consumers only after Django has initialized its model registry.
from app.consumers import PlayerConsumer
from dashboard.routing import urlpatterns as dashboard_sockets

application = ProtocolTypeRouter({
    "http": ManifestQueue(django_application),
    "websocket": URLRouter([
        path("ws/player/", PlayerConsumer.as_asgi()),
        *dashboard_sockets,
    ]),
})
