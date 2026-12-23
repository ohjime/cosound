"""Superuser-only inventory and deliberate publication of venue library sounds."""

import logging
from pathlib import PurePath

from django.contrib import messages
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.db.models import Q

from app.sound_links import private_storage_url
from core.models import Player, Sound
from media_search.licenses import allowed_licenses
from media_search.models import MediaImport

logger = logging.getLogger(__name__)
REVIEW_SALT = "core.private-sound-publication"
COPY_FIELDS = (
    "title", "artist_id", "artist_legacy", "flavor", "embeddings",
    "seamless", "duration", "trim_start", "trim_end", "loop_crossfade",
    "loudness_lufs", "loudness_gain_db",
)
CREDIT_FIELDS = (
    "provider", "provider_id", "source_url", "creator", "license",
    "license_url", "attribution",
)


class PublicationError(Exception):
    pass


def _revision(sound):
    return [sound.pk, sound.updated_at.isoformat()]


def _check_license(credits):
    for credit in credits:
        if credit.license not in allowed_licenses(credit.provider):
            raise PublicationError("A source licence is no longer allowed. Review the source before publishing.")


def publish_copy(sound_id, reviewed):
    """Copy separate media objects, tags, and credits, never change room IDs."""
    copied = []
    try:
        with transaction.atomic():
            source = get_object_or_404(
                Sound.objects.select_for_update().filter(private_player__isnull=False),
                pk=sound_id,
            )
            if source.public_copy_id:
                return source.public_copy, False
            if reviewed != _revision(source):
                raise PublicationError("This sound changed since you reviewed it. Review it again before publishing.")
            if not source.file:
                raise PublicationError("This sound has no stored audio.")
            credits = list(source.media_imports.all())
            _check_license(credits)
            result = Sound(
                published=True, **{name: getattr(source, name) for name in COPY_FIELDS},
            )
            # Different storage keys ensure editing or deleting either sound
            # cannot destroy the other's file. The original never leaves its room.
            for name in ("file", "art"):
                original = getattr(source, name)
                if original:
                    field = getattr(result, name)
                    with original.storage.open(original.name, "rb") as content:
                        field.save(PurePath(original.name).name, content, save=False)
                    copied.append((field.storage, field.name))
            result.save()
            result.tags.set(list(source.tags.all()))
            MediaImport.objects.bulk_create([
                MediaImport(sound=result, **{name: getattr(credit, name) for name in CREDIT_FIELDS})
                for credit in credits
            ])
            source.public_copy = result
            source.save(update_fields=["public_copy"])
            return result, True
    except Exception:
        for storage, key in copied:
            try:
                storage.delete(key)
            except Exception:
                logger.warning("Could not discard failed publication copy", exc_info=True)
        raise


class PrivateSoundAdminMixin:
    def get_urls(self):
        custom = [
            path("player-only/", self.admin_site.admin_view(self.private_list), name="core_sound_private_list"),
            path("player-only/<int:sound_id>/", self.admin_site.admin_view(self.private_review), name="core_sound_private_review"),
            path("player-only/<int:sound_id>/<str:kind>/", self.admin_site.admin_view(self.private_media), name="core_sound_private_media"),
        ]
        return custom + super().get_urls()

    @staticmethod
    def _require_private_admin(request):
        # Global sound moderation permission alone must not confer visibility
        # into private venue libraries. The administrator owns this workflow.
        if not request.user.is_superuser:
            raise PermissionDenied

    def private_list(self, request):
        self._require_private_admin(request)
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        sounds = Sound.objects.filter(private_player__isnull=False).select_related(
            "private_player", "public_copy", "artist",
        ).order_by("-created_at", "-pk")
        q = request.GET.get("q", "").strip()[:255]
        room = request.GET.get("room", "")
        if q:
            sounds = sounds.filter(Q(title__icontains=q) | Q(private_player__name__icontains=q))
        if room:
            if not room.isdecimal() or len(room) > 18:
                raise Http404
            sounds = sounds.filter(private_player_id=int(room))
        page = Paginator(sounds, 50).get_page(request.GET.get("page"))
        query = request.GET.copy()
        query.pop("page", None)
        return render(request, "admin/core/private_sound_list.html", {
            **self.admin_site.each_context(request), "title": "Player-only sounds",
            "opts": self.model._meta, "page_obj": page, "q": q, "room": room,
            "rooms": Player.objects.filter(private_sounds__isnull=False).distinct().order_by("name"),
            "query": query.urlencode(),
        })

    def private_review(self, request, sound_id):
        self._require_private_admin(request)
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        sound = get_object_or_404(
            Sound.objects.filter(private_player__isnull=False).select_related("private_player", "public_copy", "artist"),
            pk=sound_id,
        )
        error = None
        if request.method == "POST":
            if request.POST.get("confirm_rights") != "on":
                error = "Confirm that you have the right to share this audio and artwork publicly."
            else:
                try:
                    reviewed = signing.loads(request.POST.get("review", ""), salt=REVIEW_SALT, max_age=900)
                    copy, created = publish_copy(sound.pk, reviewed)
                except signing.BadSignature:
                    error = "Your review expired. Review the sound again before publishing."
                except PublicationError as exc:
                    error = str(exc)
                except Http404:
                    raise
                except Exception:
                    logger.exception("Could not publish a copy of sound %s", sound_id)
                    error = "Publication failed. The private sound is unchanged. Try again."
                else:
                    if created:
                        self.log_addition(request, copy, "Published separate public copy from player-only sound.")
                        messages.success(request, "Public copy published. The room's original sound is unchanged.")
                    else:
                        messages.info(request, "A public copy already exists; no duplicate was created.")
                    return HttpResponseRedirect(reverse("admin:core_sound_change", args=[copy.pk]))
        return render(request, "admin/core/private_sound_review.html", {
            **self.admin_site.each_context(request), "title": "Review player-only sound",
            "opts": self.model._meta, "sound": sound, "credits": sound.media_imports.all(),
            "review": signing.dumps(_revision(sound), salt=REVIEW_SALT), "error": error,
        }, status=400 if error else 200)

    def private_media(self, request, sound_id, kind):
        self._require_private_admin(request)
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if kind not in ("audio", "art"):
            raise Http404
        sound = get_object_or_404(Sound.objects.filter(private_player__isnull=False), pk=sound_id)
        field = sound.file if kind == "audio" else sound.art
        if not field:
            raise Http404
        url = private_storage_url(field)
        if url:
            return HttpResponseRedirect(url)
        return FileResponse(field.open("rb"))
