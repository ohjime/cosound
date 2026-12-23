import logging
import secrets

from import_export.admin import ImportExportModelAdmin
from import_export import resources, widgets, fields
from unfold.contrib.import_export.forms import ExportForm, ImportForm
import json
from django.contrib import admin, messages
from django.apps import apps as django_apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed, HttpResponseRedirect, JsonResponse
from django.urls import path, reverse
from django.utils.safestring import mark_safe
from django.utils.text import Truncator
from django.utils.html import format_html
from django.template.loader import render_to_string
from django_file_form.model_admin import FileFormAdmin, FileFormAdminMixin
from django.contrib.auth.models import Group
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from unfold.admin import ModelAdmin, TabularInline, StackedInline
from unfold.contrib.filters.admin import FieldTextFilter
from unfold.forms import AdminPasswordChangeForm, UserChangeForm, UserCreationForm
from taggit.models import Tag

from core.models import Manager, User, Sound, Player, Listener, Cosound, Artist, Set, Comment, PlayerProgram, ProgramTrackReverb, Post, Prediction
from core.forms import PlayerForm, PlayerProgramForm, ProgramTrackReverbForm, SoundForm
from core.post_admin import PostAdmin, PostLinkAdmin
from core.private_sound_admin import PrivateSoundAdminMixin
from core.player_events import publish_output_test
from core.speaker_calibration import room_calibration
from core.spatial_room import (
    InvalidGroup, LayoutConflict, LayoutEdit, OutputTest, SpeakerEdit,
    apply_layout, edit_speakers, online_channels, room_snapshot,
)
from receivers.admin import ReceiverAdminMixin
from vote.links import vote_key


logger = logging.getLogger(__name__)


class ListenerInline(StackedInline):
    model = Listener


class ManagerInline(StackedInline):
    model = Manager


class ArtistInline(StackedInline):
    model = Artist
    extra = 0


class SetInline(TabularInline):
    model = Set
    extra = 0


class PlayerInline(TabularInline):
    model = Player
    extra = 0
    fields = ["name", "program", "location", "sleeping"]
    autocomplete_fields = ["program"]


model = django_apps.get_model("django_file_form", "TemporaryUploadedFile")
admin.site.unregister(model)

admin.site.unregister(Group)


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    inlines = [ManagerInline, ArtistInline, ListenerInline]
    add_fieldsets = (
        (
            None,
            {
                "fields": (
                    "username", "email", "usable_password", "password1", "password2"
                )
            },
        ),
    )

    class Meta:
        model = User
        verbose_name = "Users"

    form = UserChangeForm
    add_form = UserCreationForm
    change_password_form = AdminPasswordChangeForm
    list_filter_submit = True
    list_filter = [("email", FieldTextFilter)]


class VectorWidget(widgets.Widget):
    def clean(self, value, row=None, **kwargs):
        if not value:
            return None
        if isinstance(value, list):
            return value
        s = str(value).strip().strip("[]")
        return [float(x) for x in s.split()]

    def render(self, value, obj=None, **kwargs):
        if value is None:
            return ""
        return str(value)


class TaggitWidget(widgets.Widget):
    def render(self, value, obj=None, **kwargs):
        if not value:
            return ""
        if hasattr(value, "names"):
            return ", ".join(value.names())
        if isinstance(value, (list, tuple)):
            return ", ".join(str(v) for v in value)
        return str(value)

    def clean(self, value, row=None, **kwargs):
        if not value:
            return []
        return [tag.strip() for tag in value.split(",") if tag.strip()]


class TagsField(fields.Field):
    def save(self, instance, row, is_m2m=False, **kwargs):
        # Tag assignment is deferred to SoundResource.after_save_instance
        # because TaggableManager doesn't support setattr and requires a saved pk.
        return


class ArtistByNameWidget(widgets.ForeignKeyWidget):
    """Resolve an artist by name on import, creating it if it doesn't exist."""

    def clean(self, value, row=None, **kwargs):
        name = (value or "").strip()
        if not name:
            return None
        artist, _ = self.model.objects.get_or_create(name=name)
        return artist

    def render(self, value, obj=None, **kwargs):
        return value.name if value else ""


class SoundResource(resources.ModelResource):
    embeddings = fields.Field(
        column_name="embeddings",
        attribute="embeddings",
        widget=VectorWidget(),
    )
    artist = fields.Field(
        column_name="artist",
        attribute="artist",
        widget=ArtistByNameWidget(Artist, "name"),
    )
    tags = TagsField(
        column_name="tags",
        attribute="tags",
        widget=TaggitWidget(),
    )

    class Meta:
        model = Sound
        import_id_fields = ["id"]
        fields = (
            "id",
            "title",
            "artist",
            "tags",
            "embeddings",
            "flavor",
            "file",
            "art",
            "published",
        )

    def get_queryset(self):
        return super().get_queryset().filter(private_player=None)

    def do_instance_save(self, instance, is_create):
        # Hidden IDs look like new records to import-export. Never let a
        # hand-supplied PK overwrite a private row or alias its storage keys.
        keys = [field.name for field in (instance.file, instance.art) if field]
        if keys and Sound.objects.filter(private_player__isnull=False).filter(
            Q(file__in=keys) | Q(art__in=keys)
        ).exists():
            raise ValidationError("Use a different storage key.")
        instance.save(force_insert=is_create)

    def after_save_instance(self, instance, row, **kwargs):
        raw = row.get("tags") if hasattr(row, "get") else None
        if raw is None:
            return
        if isinstance(raw, (list, tuple)):
            tag_list = [str(t).strip() for t in raw if str(t).strip()]
        else:
            tag_list = [t.strip() for t in str(raw).split(",") if t.strip()]
        if tag_list:
            instance.tags.set(tag_list, clear=True)
        else:
            instance.tags.clear()


@admin.register(Sound)
class SoundAdmin(PrivateSoundAdminMixin, FileFormAdmin, ModelAdmin, ImportExportModelAdmin):  # type: ignore
    form = SoundForm
    list_before_template = "admin/core/private_sound_link.html"
    resource_classes = [SoundResource]
    search_fields = ["title", "artist__name", "artist_legacy"]

    # Add Unfold's styled forms for the import/export pages
    import_form_class = ImportForm
    export_form_class = ExportForm

    list_display = ["title", "artist", "published", "created_at", "updated_at"]
    list_filter = ["published"]
    actions = ["publish_sounds", "unpublish_sounds"]
    compressed_fields = True
    fieldsets = [
        (
            None,
            {
                "fields": [
                    "title",
                    "artist",
                    "published",
                    "art",
                    "file",
                ],
            },
        ),
        (
            "Details",
            {
                "fields": [
                    "set",
                    "flavor",
                    "tags",
                    "created_by",
                ],
            },
        ),
        # How an artist's loop check was baked into the file (core.audio). A
        # record, not settings: the file already carries all of it.
        (
            "Loop check",
            {
                "classes": ["collapse"],
                "fields": [
                    "seamless",
                    "duration",
                    "trim_start",
                    "trim_end",
                    "loop_crossfade",
                    "loudness_lufs",
                    "loudness_gain_db",
                ],
            },
        ),
    ]
    readonly_fields = [
        "created_by",
        "seamless",
        "duration",
        "trim_start",
        "trim_end",
        "loop_crossfade",
        "loudness_lufs",
        "loudness_gain_db",
    ]

    def get_queryset(self, request):
        # Scope the change page, exports, bulk actions and autocomplete too.
        return super().get_queryset(request).filter(private_player=None)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    # One save per sound rather than queryset.update(): the save is what tells
    # the players holding a sound to plan again, and an unpublished sound has
    # to leave the air as soon as it is pulled.
    def _set_published(self, request, queryset, published):
        changed = 0
        for sound in queryset.filter(private_player=None).exclude(published=published):
            sound.published = published
            sound.save(update_fields=["published", "updated_at"])
            changed += 1
        verb = "Published" if published else "Unpublished"
        self.message_user(request, f"{verb} {changed} sound(s).", messages.SUCCESS)

    @admin.action(description="Publish selected sounds")
    def publish_sounds(self, request, queryset):
        self._set_published(request, queryset, True)

    @admin.action(description="Unpublish selected sounds")
    def unpublish_sounds(self, request, queryset):
        self._set_published(request, queryset, False)


admin.site.register(Post, PostAdmin)


class ProgramTrackReverbInline(TabularInline):
    model = ProgramTrackReverb
    form = ProgramTrackReverbForm
    fields = ["sound", "send_percent"]
    autocomplete_fields = ["sound"]
    extra = 0
    verbose_name = "track reverb override"
    verbose_name_plural = "Track reverb overrides"

    def get_queryset(self, request):
        return super().get_queryset(request).filter(sound__private_player=None)

    def get_autocomplete_fields(self, request):
        # Program editors can select tracks from the collection picker, even
        # when their role cannot access the Sound admin's autocomplete API.
        if self.admin_site.get_model_admin(Sound).has_view_or_change_permission(request):
            return self.autocomplete_fields
        return ()

    # Overrides are part of the program's audio settings.
    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("core.change_playerprogram")

    def has_add_permission(self, request, obj=None):
        if obj is None:
            return request.user.has_perm("core.add_playerprogram")
        return self.has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return self.has_change_permission(request, obj)

    def has_view_permission(self, request, obj=None):
        return self.has_change_permission(request, obj) or request.user.has_perm("core.view_playerprogram")


@admin.register(PlayerProgram)
class PlayerProgramAdmin(FileFormAdminMixin, PostLinkAdmin):
    form = PlayerProgramForm
    inlines = [ProgramTrackReverbInline]
    list_display = ["post"]
    filter_horizontal = ["collection"]
    autocomplete_fields = ["post", "baseline"]
    fieldsets = [
        (
            None,
            {
                "fields": [
                    "post",
                    "edit_post",
                    "collection",
                    "chime",
                    "chime_volume",
                ],
            },
        ),
        (
            "Algorithm Tuning",
            {
                "description": (
                    "These parameters apply to the player using this post. "
                    "Changes take effect while the scheduler is running."
                ),
                "fields": [
                    "algorithm_refresh_interval_seconds",
                    "algorithm_active_listener_minutes",
                    "algorithm_sleep_after_minutes",
                    "algorithm_min_layers",
                    "algorithm_max_layers",
                    "algorithm_minimum_hold_seconds",
                    "algorithm_maximum_stay_seconds",
                    "algorithm_disagreement_penalty",
                    "algorithm_exploration_probability",
                    "algorithm_exploration_size",
                    "baseline",
                ],
            },
        ),
        (
            "Audio effects",
            {
                "description": (
                    "Add a track override below to give that sound its own reverb level. "
                    "Remove the override to use the program default again."
                ),
                "fields": ["reverb_send_percent"],
            },
        ),
    ]


@admin.register(Player)
class PlayerAdmin(ReceiverAdminMixin, ModelAdmin):
    form = PlayerForm
    change_form_outer_before_template = "admin/room_layout.html"
    list_display = ["name", "manager", "sleeping", "activated_at"]
    list_filter = [("name", FieldTextFilter), "sleeping"]
    autocomplete_fields = ["program"]
    readonly_fields = [
        "playing_display",
        "control_mode",
        "control_hold_until",
        "token_display",
        "program_edit_link",
        "activated_at",
    ]
    compressed_fields = True
    fieldsets = [
        (
            "Player Info",
            {
                "fields": [
                    "name",
                    "photo",
                    "bio",
                    "manager",
                    "location",
                    "sleeping",
                    "activated_at",
                ],
            },
        ),
        (
            "Player Program",
            {
                "fields": [
                    "program",
                    "program_edit_link",
                    "program_effects_enabled",
                    "mix_transition_seconds",
                    "control_mode",
                    "control_hold_until",
                    "playing_display",
                ],
            },
        ),
        (
            "Device Runtime",
            {
                "description": (
                    "Fallback polling catches state changes missed by the live "
                    "connection. Changes reach a connected physical player immediately."
                ),
                "fields": ["state_refresh_interval_seconds"],
            },
        ),
    ]

    @admin.display(description="Writing and sound collection")
    def program_edit_link(self, obj):
        if not obj or not obj.program_id:
            return "Save the Player to create its program, or choose an existing one."
        return format_html(
            '<a href="{}">Edit {} — writing and sound collection</a>',
            reverse("admin:core_playerprogram_change", args=[obj.program_id]),
            obj.program.post.title,
        )

    def get_form(self, request, obj=None, change=False, **kwargs):
        self._current_request = request
        return super().get_form(request, obj, change, **kwargs)

    def save_model(self, request, obj, form, change):
        sleeping_changed = "sleeping" in form.changed_data
        program_changed = change and "program" in form.changed_data
        if program_changed:
            # A prediction belongs to the previous program's sound library.
            # Clear it before saving so the new program cannot appear to be
            # playing sounds it never selected.
            from core.predict import _end_current_exposure
            from django.utils import timezone

            _end_current_exposure(obj, timezone.now())
            obj.playing = Prediction.new()
            obj.activated_at = None
        if sleeping_changed and form.cleaned_data["sleeping"]:
            obj.playing = Prediction.new()
            obj.activated_at = None

        super().save_model(request, obj, form, change)

        if (sleeping_changed or program_changed) and not form.cleaned_data["sleeping"]:
            from core.predict import Algorithm

            def awaken_after_commit():
                try:
                    error = Algorithm.wake_player(obj)
                except Exception:
                    logger.exception(
                        "Player %s was saved, but its algorithm could not be resumed",
                        obj.pk,
                    )
                    messages.error(
                        request,
                        "The player was saved, but its algorithm could not be resumed.",
                    )
                    return
                if error:
                    messages.warning(request, error)

            # Admin change forms already run in an outer transaction. Waiting
            # for it to commit lets the algorithm use its own short lock phases
            # and prevents announcing playback before the edit is durable.
            transaction.on_commit(awaken_after_commit)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path("<int:object_id>/room-layout/calibration/",
                 self.admin_site.admin_view(self.room_calibration_view), name="core_player_calibration"),
            path(
                "<int:object_id>/room-layout/",
                self.admin_site.admin_view(self.room_layout_view),
                name="core_player_room_layout",
            ),
            path(
                "<int:object_id>/room-layout/test/",
                self.admin_site.admin_view(self.room_test_view),
                name="core_player_room_test",
            ),
            path(
                "<int:object_id>/room-layout/speakers/",
                self.admin_site.admin_view(self.room_speakers_view),
                name="core_player_room_speakers",
            ),
            path(
                "<int:object_id>/receivers/provision/",
                self.admin_site.admin_view(self.provision_receiver_view),
                name="core_player_provision_receiver",
            ),
            path(
                "<int:object_id>/receivers/<int:receiver_id>/revoke/",
                self.admin_site.admin_view(self.revoke_receiver_view),
                name="core_player_revoke_receiver",
            ),
            path(
                "<int:object_id>/regenerate-token/",
                self.admin_site.admin_view(self.regenerate_token_view),
                name="core_player_regenerate_token",
            ),
        ]
        return custom + urls

    def room_layout_view(self, request, object_id):
        player = self.get_object(request, object_id)
        if player is None:
            raise Http404
        if request.method == "GET":
            if not self.has_view_or_change_permission(request, player):
                raise PermissionDenied
            return JsonResponse(room_snapshot(player, admin=True, include_private=False))
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request, player):
            raise PermissionDenied
        try:
            edit = LayoutEdit.model_validate_json(request.body)
            if edit.motion and edit.motion.scope == "program" and not request.user.has_perm("core.change_playerprogram"):
                return JsonResponse({"error": "You can edit room motion, but not the program default."}, status=403)
            return JsonResponse(apply_layout(player.pk, edit, include_private=False))
        except LayoutConflict as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        except ValueError:
            return JsonResponse({"error": "Invalid room edit. Check the node IDs and coordinates."}, status=400)

    def room_calibration_view(self, request, object_id):
        player = self.get_object(request, object_id)
        if player is None:
            raise Http404
        if not self.has_change_permission(request, player):
            raise PermissionDenied
        return room_calibration(request, player)

    def room_test_view(self, request, object_id):
        """Sound one output alone so an operator can find it in the room."""
        player = self.get_object(request, object_id)
        if player is None:
            raise Http404
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        # It makes noise in the room, so it needs the same right as moving one.
        if not self.has_change_permission(request, player):
            raise PermissionDenied
        try:
            output_id = OutputTest.model_validate_json(request.body).id
        except ValueError:
            return JsonResponse({"error": "Invalid speaker. Reload the map and try again."}, status=400)
        if player.playing.paused:
            return JsonResponse({"error": "Resume playback before testing a speaker."}, status=409)
        if player.muted:
            return JsonResponse({"error": "Unmute the player in PLAYING before testing a speaker."}, status=409)
        found = online_channels(player.pk, output_id)
        if found is None:
            return JsonResponse(
                {"error": "That speaker is offline. Start its player, wait for it to show online, then test it."},
                status=409,
            )
        instance_id, channels = found
        if not publish_output_test(player.pk, instance_id, channels):
            return JsonResponse({"error": "Could not reach the players. Try again in a moment."}, status=503)
        return JsonResponse({"id": output_id, "channels": channels})

    def room_speakers_view(self, request, object_id):
        """Group or split a speaker's channels, or switch a speaker off or on."""
        player = self.get_object(request, object_id)
        if player is None:
            raise Http404
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not self.has_change_permission(request, player):
            raise PermissionDenied
        try:
            edit = SpeakerEdit.model_validate_json(request.body)
            return JsonResponse(edit_speakers(player.pk, edit, include_private=False))
        except LayoutConflict as exc:
            return JsonResponse({"error": str(exc)}, status=409)
        except InvalidGroup as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        except ValueError:
            return JsonResponse({"error": "Invalid speaker change. Reload the map and try again."}, status=400)

    def regenerate_token_view(self, request, object_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        player = self.credential_player(request, object_id)
        player.token = secrets.token_hex(32)
        player.save(update_fields=["token"])
        messages.success(request, "Vote key regenerated. Replace the old NFC links.")
        return HttpResponseRedirect(
            reverse("admin:core_player_change", args=[player.pk])
        )

    @admin.display(description="Vote key")
    def token_display(self, obj):
        if not obj or not obj.pk:
            return "Save this player first."
        return format_html(
            '<input type="text" readonly value="{}" aria-label="Vote key" class="font-mono w-full">'
            '<p>Use this key for NFC links. For playback, '
            '<a class="underline" href="#receivers">provision a receiver</a>.</p>',
            vote_key(obj),
        )

    @admin.display(description="Last Updated Cosound")
    def playing_display(self, obj):
        playing = obj.playing
        layers = []
        if playing is not None:
            data = playing.model_dump() if hasattr(playing, "model_dump") else playing
            layers = (data or {}).get("layers", []) or []

        if not layers:
            return mark_safe(
                '<div class="text-sm text-font-subtle-light dark:text-font-subtle-dark">'
                "Nothing playing"
                "</div>"
            )

        sound_ids = [l.get("sound_id") for l in layers if l.get("sound_id") is not None]
        sounds = Sound.objects.filter(private_player=None).in_bulk(sound_ids)

        rows = []
        for layer in layers:
            sid = layer.get("sound_id")
            gain = float(layer.get("sound_gain", 0) or 0)
            pct = max(0, min(100, round(gain * 100)))
            sound = sounds.get(sid)
            if sound is None:
                continue
            title = sound.title
            artist = sound.artist_name if sound else ""
            meta = f"{artist} &middot; #{sid}" if artist else f"#{sid}"
            rows.append(f"""
                <div class="flex items-center gap-3 py-2 border-b border-base-200 dark:border-base-800 last:border-0">
                  <div class="flex-1 min-w-0">
                    <div class="font-medium text-font-default-light dark:text-font-default-dark truncate">{title}</div>
                    <div class="text-xs text-font-subtle-light dark:text-font-subtle-dark truncate">{meta}</div>
                  </div>
                  <div class="w-40 shrink-0">
                    <div class="h-2 rounded-full bg-base-200 dark:bg-base-800 overflow-hidden">
                      <div class="h-full bg-primary-600 dark:bg-primary-500" style="width: {pct}%"></div>
                    </div>
                  </div>
                  <div class="w-12 text-right tabular-nums text-xs text-font-default-light dark:text-font-default-dark">{gain:.2f}</div>
                </div>
                """)
        return mark_safe(
            '<div class="rounded-default border border-base-200 dark:border-base-800 px-4 py-2 bg-white dark:bg-base-900">'
            + "".join(rows)
            + "</div>"
        )


@admin.register(Manager)
class ManagerAdmin(ModelAdmin):
    list_display = ["name", "user", "created_at"]
    list_filter = [("name", FieldTextFilter)]
    inlines = [PlayerInline]


@admin.register(Artist)
class ArtistAdmin(ModelAdmin):
    list_display = ["name", "user", "created_at"]
    list_filter = [("name", FieldTextFilter)]
    inlines = [SetInline]
    compressed_fields = True
    fieldsets = [
        (
            None,
            {"fields": ["user", "name", "bio", "url"]},
        ),
        (
            "Media",
            {"fields": ["avatar", "cover"]},
        ),
    ]


@admin.register(Set)
class SetAdmin(ModelAdmin):
    list_display = ["name", "artist", "created_at"]
    list_filter = [("name", FieldTextFilter)]


@admin.register(Listener)
class ListenerAdmin(ModelAdmin):
    list_display = ["user", "created_at"]
    readonly_fields = ["collection_display", "created_at", "updated_at"]
    change_form_outer_after_template = "admin/listener_test_point.html"
    compressed_fields = True
    fieldsets = [
        (
            None,
            {"fields": ["user", "created_at", "updated_at"]},
        ),
        (
            "Collection",
            {"classes": ["tab"], "fields": ["collection_display"]},
        ),
    ]

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/set-test-point/",
                self.admin_site.admin_view(self.set_test_point_view),
                name="core_listener_set_test_point",
            ),
        ]
        return custom + urls

    def change_view(self, request, object_id, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context.update(
            {
                "test_point_tags": Tag.objects.order_by("name"),
                "set_test_point_url": reverse(
                    "admin:core_listener_set_test_point", args=[object_id]
                ),
            }
        )
        return super().change_view(
            request,
            object_id,
            form_url=form_url,
            extra_context=extra_context,
        )

    def set_test_point_view(self, request, object_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])

        listener = self.get_object(request, object_id)
        if listener is None:
            messages.error(request, "Listener not found.")
            return HttpResponseRedirect(reverse("admin:core_listener_changelist"))
        if not self.has_change_permission(request, listener):
            raise PermissionDenied

        redirect_url = reverse("admin:core_listener_change", args=[listener.pk])
        tag_id = request.POST.get("test_point_tag")
        try:
            tag = Tag.objects.filter(pk=tag_id).first() if tag_id else None
        except (TypeError, ValueError):
            tag = None
        if tag is None:
            messages.error(request, "Select a valid tag before setting a test point.")
            return HttpResponseRedirect(redirect_url)

        sound_ids = list(
            Sound.objects.filter(tags=tag, private_player=None).values_list("pk", flat=True).distinct()
        )
        with transaction.atomic():
            listener.collection.clear()
            if sound_ids:
                listener.collection.add(*sound_ids)

        if sound_ids:
            sound_label = "sound" if len(sound_ids) == 1 else "sounds"
            messages.success(
                request,
                f'Set test point to "{tag.name}" and replaced the collection '
                f"with {len(sound_ids)} {sound_label}.",
            )
        else:
            messages.warning(
                request,
                f'Set test point to "{tag.name}". No sounds use this tag, '
                "so the collection is now empty.",
            )
        return HttpResponseRedirect(redirect_url)

    @admin.display(description="Saved sounds")
    def collection_display(self, obj):
        sounds = list(obj.collection.filter(private_player=None).order_by("title")) if obj else []
        if not sounds:
            return mark_safe(
                '<div class="text-sm text-font-subtle-light dark:text-font-subtle-dark">'
                "Empty collection"
                "</div>"
            )
        rows = []
        for s in sounds:
            url = reverse("admin:core_sound_change", args=[s.pk])
            rows.append(
                f'<li class="py-2 border-b border-base-200 dark:border-base-800 last:border-0">'
                f'<a href="{url}" class="font-medium text-font-default-light dark:text-font-default-dark hover:underline">{s.title}</a>'
                f'<span class="text-xs text-font-subtle-light dark:text-font-subtle-dark"> &middot; {s.artist_name} &middot; #{s.pk}</span>'
                f"</li>"
            )
        return mark_safe(
            '<ul class="rounded-default border border-base-200 dark:border-base-800 px-4 bg-white dark:bg-base-900 list-none m-0">'
            + "".join(rows)
            + "</ul>"
        )


@admin.register(Cosound)
class CosoundAdmin(ModelAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).exclude(layers__private_player__isnull=False)

    list_display = ["created_at"]
    # Present so other admins can autocomplete a cosound (explore posts pick
    # one this way). `=id` is an exact match rather than the default icontains:
    # a cosound has no name to search, and LIKE against an integer primary key
    # is an error on Postgres. The hashid is the other handle a person has on
    # a specific mix, and it is a text column, so it takes the usual match.
    search_fields = ["=id", "hashid"]


@admin.register(Comment)
class CommentAdmin(ModelAdmin):
    list_display = ["comment_preview", "post", "username", "created_at"]
    list_select_related = ["post", "user"]
    list_filter = ["created_at"]
    search_fields = ["user__username", "post__title", "body"]
    readonly_fields = ["post", "user", "body", "created_at"]

    @admin.display(description="Comment")
    def comment_preview(self, obj):
        return Truncator(" ".join(obj.body.split())).chars(100)

    @admin.display(description="Username", ordering="user__username")
    def username(self, obj):
        if not obj.user.is_anonymous_account:
            return obj.user.username
        return format_html(
            '<span class="inline-flex items-center gap-1.5">{}'
            '<span class="material-symbols-outlined" role="img" '
            'aria-label="Anonymous account" title="Anonymous account">person_off</span></span>',
            obj.user.username,
        )
