from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_GET, require_POST
from unfold.admin import ModelAdmin

from . import oauth
from .models import FreesoundConnection, MediaImport
from .transport import ProviderError


class SuperuserReadOnly(ModelAdmin):
    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MediaImport)
class MediaImportAdmin(SuperuserReadOnly):
    list_display = ("provider", "provider_id", "creator", "license", "sound_id", "imported_at")
    list_filter = ("license", "provider")
    search_fields = ("creator", "provider_id", "attribution")
    ordering = ("-imported_at",)


@admin.register(FreesoundConnection)
class FreesoundConnectionAdmin(SuperuserReadOnly):
    def has_view_permission(self, request, obj=None):
        return settings.FREESOUND_ENABLED and super().has_view_permission(request, obj)

    def get_urls(self):
        # No generic change/history views or serialized models with credentials.
        wrap = self.admin_site.admin_view
        return [
            path("", wrap(self.changelist_view), name="media_search_freesoundconnection_changelist"),
            path("connect/", wrap(self.connect), name="media_search_freesound_connect"),
            path("callback/", wrap(self.callback), name="media_search_freesound_callback"),
            path("disconnect/", wrap(self.disconnect), name="media_search_freesound_disconnect"),
        ]

    def _authorize(self, request):
        if not settings.FREESOUND_ENABLED:
            raise Http404
        if not request.user.is_superuser:
            raise PermissionDenied

    @method_decorator(require_GET)
    def changelist_view(self, request, extra_context=None):
        self._authorize(request)
        return TemplateResponse(request, "media_search/connection.html", {
            **self.admin_site.each_context(request), "title": "Freesound connection",
            "connected": oauth.connected(), "callback": oauth.callback_url(request),
        })

    def _back(self):
        response = HttpResponseRedirect(reverse("admin:media_search_freesoundconnection_changelist"))
        response["Referrer-Policy"] = "no-referrer"
        return response

    @method_decorator(require_POST)
    def connect(self, request):
        self._authorize(request)
        try:
            return HttpResponseRedirect(oauth.begin(request))
        except ProviderError as error:
            messages.error(request, str(error))
            return self._back()

    @method_decorator(require_GET)
    def callback(self, request):
        self._authorize(request)
        try:
            oauth.finish(request)
            messages.success(request, "Freesound connected.")
        except ProviderError as error:
            messages.error(request, str(error))
        return self._back()

    @method_decorator(require_POST)
    def disconnect(self, request):
        self._authorize(request)
        oauth.disconnect(request)
        messages.success(request, "Freesound disconnected. Revoke CoSound access in Freesound settings as well.")
        return self._back()
