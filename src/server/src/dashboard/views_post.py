"""Preview and edit the Post already attached to a managed room."""

import json
import re

from django import forms
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_http_methods

from core.fonts import TAILWIND_SANS, discover_article_fonts
from core.forms import POST_TYPOGRAPHY_FIELDS, VOTE_SPACING_FIELDS
from core.models import Player, Post
from core.renderer import render_markdown

from .events import notify_dashboard
from .permissions import can_operate
from .views import dashboard_required


# PlayerProgram.post is required and protected. Keep the same Post, composer,
# slug and discussion across edits, including publication changes.
POST_FIELDS = (
    "announcers_call", "title", "greeting_style", "font_family", "article",
    "authors", "publication_date", *POST_TYPOGRAPHY_FIELDS,
    "vote_heading_text", "vote_heading_font", "vote_heading_size", "vote_heading_style",
    "vote_hide_playing", "vote_hide_room_name", "vote_room_label", *VOTE_SPACING_FIELDS,
)
INVALID_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def _fonts():
    fonts = sorted(discover_article_fonts().values(), key=lambda font: font.label.casefold())
    return [{"value": "", "label": "Tailwind Sans", "stack": TAILWIND_SANS}] + [
        {"value": font.identifier, "label": font.label, "stack": font.css_stack} for font in fonts
    ]


class RoomPostForm(forms.ModelForm):
    # Markdown indentation matters. Validate article text without trimming it.
    article = forms.CharField(required=False, strip=False)

    class Meta:
        model = Post
        fields = POST_FIELDS

    def __init__(self, *args, fonts, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [(font["value"], font["label"]) for font in fonts]
        for name in ("font_family", "title_font", "vote_heading_font"):
            self.fields[name] = forms.ChoiceField(choices=choices, required=False)

    def clean_authors(self):
        # The model validator also checks names, roles, keys and URL syntax.
        authors = []
        for item in self.cleaned_data["authors"] or []:
            if not isinstance(item, dict) or not all(
                isinstance(value, str) and not INVALID_TEXT.search(value) for value in item.values()
            ):
                raise forms.ValidationError("Enter an author name, role and optional web address.")
            item = {key: value.strip() for key, value in item.items()}
            if item.get("url") and not item["url"].lower().startswith(("https://", "http://")):
                raise forms.ValidationError("Use an HTTP or HTTPS web address for each author.")
            authors.append(item)
        return authors

    def clean_publication_date(self):
        value = self.cleaned_data["publication_date"]
        old = self.instance.publication_date
        if old and value == old.replace(microsecond=0):
            # A datetime-local control only displays seconds.
            return old
        return value


def _scope(user, player, post, *, lock=False):
    # Lock the writing first, then all linked programs and their players in
    # stable order. A concurrent change of program or manager must not open
    # another room's writing for editing.
    rooms = (
        Player.objects.filter(program__post=post).select_related("manager", "program")
        .only("pk", "manager__user_id", "program__post_id").order_by("pk")
    )
    if lock:
        rooms = rooms.select_for_update()
    managed = [room.pk for room in rooms if can_operate(user, room)]
    if player.pk not in managed:
        raise Http404
    if post.public_posts.exists():
        return [], "This post is shared with Explore. Ask an administrator to edit it."
    # A program with no assigned player also has no current manager.
    if len(managed) != post.player_programs.count():
        return [], "This post is shared with a program outside your control. Ask an administrator to edit it."
    return managed, ""


def _version(post, rooms):
    # Include the destinations as well as the writing. Another room linked
    # since opening the editor needs a fresh review even if the text is equal.
    data = [post.pk, post.updated_at.isoformat(), rooms, _values(post)]
    return salted_hmac("dashboard.post", json.dumps(data, sort_keys=True), algorithm="sha256").hexdigest()


def _values(post):
    values = {name: getattr(post, name) for name in POST_FIELDS}
    date = post.publication_date
    values["publication_date"] = (
        timezone.localtime(date).replace(tzinfo=None).isoformat(timespec="seconds") if date else ""
    )
    return values


def _html(article):
    return render_markdown(article, preserve_line_breaks=True)


def _editor(post, rooms, reason, fonts):
    return JsonResponse({
        "post": _values(post), "version": _version(post, rooms),
        "can_edit": bool(rooms), "reason": reason, "shared_count": len(rooms),
        "timezone": timezone.get_current_timezone_name(), "fonts": fonts,
        "html": _html(post.article),
    })


def _valid_type(name, value):
    # Form widgets accept HTML strings, but a JSON object must never turn
    # into the text of a title or a truthy checkbox value.
    field = RoomPostForm.base_fields[name]
    if name == "authors":
        return isinstance(value, list)
    if isinstance(field, forms.BooleanField):
        return isinstance(value, bool)
    if isinstance(field, forms.IntegerField):
        # A cleared number input sends null. Let the form distinguish a
        # required size from the optional vote heading override.
        return value is None or type(value) in (str, int)
    if value is None:
        return name == "publication_date"
    return isinstance(value, str) and not INVALID_TEXT.search(value)


def _command(request):
    if request.content_type != "application/json":
        return None
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        return None
    if (
        not isinstance(data, dict) or set(data) != {"action", "version", "post"}
        or data["action"] not in ("preview", "save") or not isinstance(data["version"], str)
        or not isinstance(data["post"], dict) or not data["post"]
        or data["post"].keys() - set(POST_FIELDS)
        or not all(_valid_type(name, value) for name, value in data["post"].items())
    ):
        return None
    return data


@dashboard_required
@require_http_methods(["GET", "POST"])
def post(request, player):
    current = player.program.post
    if request.method == "GET":
        rooms, reason = _scope(request.user, player, current)
        return _editor(current, rooms, reason, _fonts())

    data = _command(request)
    if not data:
        return JsonResponse({"error": "Send the post fields and their version as JSON."}, status=400)
    save = data["action"] == "save"
    with transaction.atomic():
        if save:
            current = get_object_or_404(Post.objects.select_for_update(), pk=current.pk)
        rooms, reason = _scope(request.user, player, current, lock=save)
        if not rooms:
            return JsonResponse({"error": reason}, status=403)
        if data["version"] != _version(current, rooms):
            return JsonResponse({"error": "The post changed. Reload it before saving."}, status=409)
        changes = data["post"]
        if not save:
            article = changes.get("article")
            if not isinstance(article, str):
                return JsonResponse({"error": "Enter article text to preview."}, status=400)
            return JsonResponse({"html": _html(article)})

        fonts = _fonts()
        form = RoomPostForm({**_values(current), **changes}, instance=current, fonts=fonts)
        if not form.is_valid():
            errors = {key: list(messages) for key, messages in form.errors.items()}
            return JsonResponse({"error": "Check the highlighted post fields.", "errors": errors}, status=400)
        form.save()
        for room_id in rooms:
            notify_dashboard(room_id, "post")
    return _editor(current, rooms, reason, fonts)
