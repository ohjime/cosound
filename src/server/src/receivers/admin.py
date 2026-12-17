"""Receiver controls belong to the Player change page and its permissions."""

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from receivers.models import Receiver


class ProvisionForm(forms.ModelForm):
    class Meta:
        model = Receiver
        fields = ["name"]


class ReceiverAdminMixin:
    change_form_outer_after_template = "receivers/panel.html"

    def render_change_form(self, request, context, *args, **kwargs):
        context["legacy_enabled"] = settings.RECEIVER_LEGACY_TOKENS_ENABLED
        return super().render_change_form(request, context, *args, **kwargs)

    def credential_player(self, request, object_id):
        player = self.get_object(request, object_id)
        if player is None:
            raise Http404
        if not self.has_change_permission(request, player):
            raise PermissionDenied
        return player

    @method_decorator(require_POST)
    @sensitive_variables("token")
    def provision_receiver_view(self, request, object_id):
        player = self.credential_player(request, object_id)
        form = ProvisionForm(request.POST)
        back = reverse("admin:core_player_change", args=[player.pk]) + "#receivers"
        if not form.is_valid():
            messages.error(request, "Enter a receiver name of 1–80 characters.")
            return HttpResponseRedirect(back)

        receiver, token = Receiver.provision(player=player, name=form.cleaned_data["name"])
        self.log_change(request, player, f"Provisioned receiver {receiver.pk}.")
        # Only this uncached POST response contains the secret. No messages,
        # session storage, admin scripts or external resources on this page.
        response = render(request, "receivers/issued.html", {
            "receiver": receiver, "token": token, "back": back,
        })
        response["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
        )
        response["Referrer-Policy"] = "no-referrer"
        return response

    @method_decorator(require_POST)
    def revoke_receiver_view(self, request, object_id, receiver_id):
        player = self.credential_player(request, object_id)
        receiver = get_object_or_404(player.receivers, pk=receiver_id)
        receiver.revoke()
        self.log_change(request, player, f"Revoked receiver {receiver.pk}.")
        messages.success(request, "Receiver revoked.")
        return HttpResponseRedirect(reverse("admin:core_player_change", args=[player.pk]) + "#receivers")
