"""Channels routes, also used as a URLconf to reverse the browser socket."""

from channels.auth import AuthMiddlewareStack
from django.conf import settings
from django.http.request import split_domain_port, validate_host
from django.urls import path
from django.utils.http import is_same_domain

from .consumers import DashboardConsumer


def _trusted_origin(headers):
    origins = [v.lower() for k, v in headers if k.lower() == b"origin"]
    hosts = [v.lower() for k, v in headers if k.lower() == b"host"]
    if len(origins) != 1:
        return False
    scheme, _, authority = origins[0].decode("latin1").partition("://")
    domain, port = split_domain_port(authority)
    if not domain or scheme not in ("https", "http"):
        return False
    # Browser sockets are same-origin. A wildcard in ALLOWED_HOSTS shouldn't
    # let one subdomain use a session cookie belonging to another.
    if hosts and hosts != [authority.encode("latin1")]:
        return False
    allowed = [h for h in settings.ALLOWED_HOSTS if h != "*"]
    if settings.DEBUG:
        allowed.extend([".localhost", "127.0.0.1", "[::1]"])
    standard_https = scheme == "https" and port in ("", "443")
    if validate_host(domain, allowed) and (settings.DEBUG or standard_https):
        return True
    for origin in settings.CSRF_TRUSTED_ORIGINS:
        trusted_scheme, _, pattern = origin.lower().partition("://")
        if trusted_scheme == scheme and is_same_domain(authority, pattern.removeprefix("*")):
            return True
    return False


_authenticated_socket = AuthMiddlewareStack(DashboardConsumer.as_asgi())


async def dashboard_socket(scope, receive, send):
    # Reject before loading a session or opening the Redis subscription.
    if not settings.OPERATOR_DASHBOARD_ENABLED or not _trusted_origin(scope.get("headers", ())):
        await receive()
        await send({"type": "websocket.close", "code": 4403})
        return
    await _authenticated_socket(scope, receive, send)


urlpatterns = [
    path("ws/dashboard/players/<int:player_id>/", dashboard_socket, name="dashboard-socket"),
]
