"""Room-specific card generation with the same signed URL as the public vote."""
from urllib.parse import urlencode

from django import forms
from django.http import HttpResponse, HttpResponseBadRequest
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.http import require_GET

from vote.links import vote_url

from .nfc_artwork import encode_image, qr_image, render_card
from .views import dashboard_required, render_tab


class NFCCardForm(forms.Form):
    section = forms.CharField(required=False, max_length=60)
    choice = forms.ChoiceField(required=False, choices=(
        ("", "No preference"), ("1", "Like"), ("0", "Dislike"),
    ))


def _params(request, player):
    form = NFCCardForm(request.GET)
    if not form.is_valid():
        return form, None, None
    data = {key: value for key, value in form.cleaned_data.items() if value}
    suffix = urlencode(data)
    link = vote_url(request, player)
    if suffix:
        link += "&" + suffix
    return form, data, link


@dashboard_required
@require_GET
def nfc(request, player):
    form, params, link = _params(request, player)
    context = {"section": request.GET.get("section", "")[:60], "choice": request.GET.get("choice", ""),
               "input_error": "Use a section name of 60 characters or fewer and a valid card type." if link is None else ""}
    if link is not None:
        suffix = urlencode(params)
        image_url = reverse("dashboard:nfc-preview", args=[player.pk])
        context.update(
            nfc_vote_url=link,
            preview_url=f"{image_url}?{suffix}",
            png_url=reverse("dashboard:nfc-download", args=[player.pk, "png"]) + "?" + suffix,
            pdf_url=reverse("dashboard:nfc-download", args=[player.pk, "pdf"]) + "?" + suffix,
            qr_url=reverse("dashboard:nfc-download", args=[player.pk, "qr"]) + "?" + suffix,
        )
    return render_tab(request, player, "nfc", **context)


def _asset_response(request, player, format, download=False):
    _, params, link = _params(request, player)
    if link is None or format not in ("png", "pdf", "qr"):
        return HttpResponseBadRequest("Invalid card type or section.")
    try:
        image = qr_image(link) if format == "qr" else render_card(
            link, player.name, params.get("section", ""), params.get("choice", ""),
        )
        content = encode_image(image, format)
    except (ValueError, TypeError):
        return HttpResponseBadRequest("Unable to render this card.")
    is_pdf = format == "pdf"
    response = HttpResponse(content, content_type="application/pdf" if is_pdf else "image/png")
    if download:
        filename = slugify(player.name)[:60] or f"player-{player.pk}"
        if params.get("section"):
            filename += "-" + (slugify(params["section"])[:40] or "section")
        if params.get("choice"):
            filename += "-like" if params["choice"] == "1" else "-dislike"
        if format == "qr":
            filename += "-qr"
        else:
            filename += "-nfc"
        filename += ".pdf" if is_pdf else ".png"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@dashboard_required
@require_GET
def preview(request, player):
    return _asset_response(request, player, "png")


@dashboard_required
@require_GET
def download(request, player, format):
    return _asset_response(request, player, format, download=True)
