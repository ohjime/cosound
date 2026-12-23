import hashlib
import math
import secrets
import uuid
from decimal import Decimal
from pathlib import PurePath
from typing import List

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.validators import (
    FileExtensionValidator,
    MaxValueValidator,
    MinValueValidator,
    URLValidator,
)
from django.db import models as DjangoDB
from django.db import router, transaction
from django.urls import reverse
from django.utils import timezone
from django_pydantic_field import SchemaField
from pgvector.django import VectorField
from pydantic import BaseModel, Field
from taggit.managers import TaggableManager

from core.fonts import article_font_css_stack
from core.layers import LayerSpec
from core.utils import (
    _get_sound_classifier,
    _get_sound_dimension,
    generate_layers_string,
    get_random_avatar_url,
)
from core.validators import validate_chime
from vote.links import vote_url


MIN_ALGORITHM_REFRESH_SECONDS = 5
MIN_PLAYER_STATE_REFRESH_SECONDS = 5
MAX_ALGORITHM_LAYERS = 5
PLAYBACK_SYNC_LEAD_SECONDS = 2.0
DEFAULT_MIX_TRANSITION_SECONDS = 8.0
PAUSE_FADE_SECONDS = 3.0


def chime_upload_path(instance, filename):
    """Give every chime upload a new immutable storage key.

    The original filename cannot be used as a cache version: S3 is allowed to
    overwrite an existing key, and its signed URL may change between requests.
    """
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    suffix = f".{suffix}" if suffix else ""
    return f"chimes/{uuid.uuid4().hex}{suffix}"


def sound_upload_path(instance, filename):
    return f"sounds/{uuid.uuid4().hex}{PurePath(filename).suffix.lower()}"


def sound_art_upload_path(instance, filename):
    return f"sound_arts/{uuid.uuid4().hex}{PurePath(filename).suffix.lower()}"


class SoundQuerySet(DjangoDB.QuerySet):
    def published(self):
        return self.filter(published=True, private_player__isnull=True)

    def for_player(self, player):
        """Already scheduled layers can outlive membership in a program."""
        return self.published() | self.filter(private_player=player)

    def visible_to(self, user):
        """Published sounds, plus the ones this user uploaded and is waiting on.

        An artist's own sound is theirs to build with from the moment it is
        created, before anyone has reviewed it; nobody else sees it until then.
        """
        if user is None or not user.is_authenticated:
            return self.published()
        return self.filter(
            DjangoDB.Q(published=True) | DjangoDB.Q(artist__user=user),
            private_player__isnull=True,
        )


class Sound(DjangoDB.Model):
    objects = SoundQuerySet.as_manager()

    # Never SET_NULL here. Losing the player must not publish its library.
    private_player = DjangoDB.ForeignKey(
        "Player", null=True, editable=False, related_name="private_sounds",
        on_delete=DjangoDB.PROTECT,
    )
    # An explicit staff publication is a separate sound, leaving the room's
    # original ID, media, mixes and permissions intact.
    public_copy = DjangoDB.OneToOneField(
        "self", null=True, blank=True, editable=False,
        on_delete=DjangoDB.SET_NULL, related_name="private_original",
    )
    # Who uploaded it. A player may edit the sounds its manager created.
    created_by = DjangoDB.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False, related_name="created_sounds",
        on_delete=DjangoDB.SET_NULL,
        help_text="The account that uploaded this sound. Empty when that was never recorded.",
    )
    file = DjangoDB.FileField(upload_to=sound_upload_path)
    title = DjangoDB.CharField(max_length=255)
    artist = DjangoDB.ForeignKey(
        "Artist",
        on_delete=DjangoDB.SET_NULL,
        null=True,
        blank=True,
        related_name="sounds",
    )
    # Optional grouping of an artist's sounds. A sound with no set is a "single".
    set = DjangoDB.ForeignKey(
        "Set",
        on_delete=DjangoDB.SET_NULL,
        null=True,
        blank=True,
        default=None,
        related_name="sounds",
    )
    # Legacy free-text artist, kept so the artist FK can be backfilled. Unused
    # by the app going forward; safe to drop once the migration is verified.
    artist_legacy = DjangoDB.CharField(max_length=255, blank=True, null=True)
    tags = TaggableManager(blank=True)
    art = DjangoDB.ImageField(
        upload_to=sound_art_upload_path, blank=True, null=True, max_length=255
    )
    flavor = DjangoDB.TextField(blank=True, null=True, max_length=200)
    # Whether cosound has reviewed this sound and let it out to everyone. Only
    # staff set it, from the admin. An artist's upload starts unpublished: it
    # plays in its own artist's mixes, and nowhere else — not the picker, not
    # other listeners' saved mixes, not a player's program.
    published = DjangoDB.BooleanField(
        default=False,
        help_text=(
            "Reviewed and cleared for everyone. Unpublished sounds are heard "
            "only by the artist who uploaded them."
        ),
    )
    embeddings = VectorField(null=True, dimensions=_get_sound_dimension())
    # What the loop check baked into the file when an artist saved this sound
    # (core.audio.bake_sound). The file already carries every one of them —
    # these say how it was made, and nothing reads them back to change it.
    # All empty on a sound that never went through the check.
    seamless = DjangoDB.BooleanField(
        default=False,
        help_text=(
            "Baked into a seamless loop when its artist saved it: it plays back "
            "to back with no join, so a new mix starts it as one copy with no gaps."
        ),
    )
    duration = DjangoDB.FloatField(null=True, blank=True, help_text="Seconds, as stored.")
    trim_start = DjangoDB.FloatField(
        null=True, blank=True, help_text="Where the kept audio began in the upload, in seconds."
    )
    trim_end = DjangoDB.FloatField(
        null=True, blank=True, help_text="Where the kept audio ended in the upload, in seconds."
    )
    loop_crossfade = DjangoDB.FloatField(
        null=True, blank=True, help_text="Seconds of the tail folded into the head at the seam."
    )
    loudness_lufs = DjangoDB.FloatField(
        null=True, blank=True, help_text="Integrated loudness of the stored file (LUFS)."
    )
    loudness_gain_db = DjangoDB.FloatField(
        null=True, blank=True, help_text="Gain applied to reach it, in dB."
    )
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    def __str__(self):
        return "Player-only sound" if self.private_player_id else self.title

    @property
    def artist_name(self) -> str:
        """Display name of the artist, falling back to the legacy text."""
        if self.artist_id:
            return self.artist.name
        return self.artist_legacy or ""

    @property
    def artist_url(self) -> str:
        """The artist's own page, when they have given us one.

        Empty for a legacy credit, which is a name in a text column with no
        Artist row — and so nowhere to keep a URL — behind it. That empty
        string is what the carousel reads to decide whether pressing the name
        leaves for the artist's own site or opens our details modal instead.
        """
        if self.artist_id:
            return self.artist.url or ""
        return ""

    def save(self, *args, **kwargs):
        if self.embeddings is None:
            classifier = _get_sound_classifier()
            self.embeddings = classifier(self.pk)
        super().save(*args, **kwargs)

    def public_credits(self):
        """Attribution only, never private file URLs or venue information."""
        return [
            {"provider": row.provider, "creator": row.creator,
             "source_url": row.source_url, "license": row.license,
             "license_url": row.license_url, "attribution": row.attribution}
            for row in self.media_imports.all()
        ]

    def asLayer(self, with_gain=1.0):
        if self.private_player_id is not None:
            raise ValueError("Player-only media cannot be used in a public layer.")
        # Every surface that mounts a soundscape spreads this dict, so a field
        # added here reaches the library, the explore card, the swap picker and
        # the save dialog at once. `artist_url` rides along with the name it belongs
        # to: the two are one credit, and a layer carrying one without the
        # other is how a name comes to point at the wrong artist's site.
        credits = self.public_credits()
        return {
            "sound_id": self.pk,
            "sound_file": self.file.url,
            **({"credits": credits} if credits else {}),
            "sound_gain": with_gain,
            "sound_title": self.title,
            "sound_artist": self.artist_name,
            "artist_url": self.artist_url,
            # Only ever false for the artist who uploaded it — nobody else is
            # served an unpublished sound — so the card can say it is waiting.
            "published": self.published,
            # A baked loop enters a mix as one copy, back to back (the store's
            # normalizeUiLayer); its settings say what it was levelled to.
            "seamless": self.seamless,
            "loudness_lufs": self.loudness_lufs,
        }


class SoundLayer(DjangoDB.Model):
    """One sound in a Cosound: how loud it sits, and how it plays.

    The timing columns are core.layers.LayerSpec's, and their defaults are the
    schedule every layer had before they existed — two drifting copies, without
    end — so every row saved before them plays exactly as it did. The web player
    reads them (Cosound.as_layers); the venue player plays a layer's sound at its
    gain and ignores the rest.
    """

    sound = DjangoDB.ForeignKey(Sound, on_delete=DjangoDB.CASCADE)
    mix = DjangoDB.ForeignKey("Cosound", on_delete=DjangoDB.CASCADE)
    gain = DjangoDB.DecimalField(max_digits=3, decimal_places=2)
    playback_rate = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=Decimal("1.00"),
        validators=[MinValueValidator(Decimal("0.25")), MaxValueValidator(Decimal("2.00"))],
    )
    stretch = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=2,
        default=Decimal("1.75"),
        validators=[MinValueValidator(Decimal("0.50")), MaxValueValidator(Decimal("4.00"))],
        help_text="Spacing: a pass repeats every length × this. 1 is back to back.",
    )
    second_copy = DjangoDB.BooleanField(default=True)
    repetitions = DjangoDB.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(16)],
        help_text="Periods per cycle.",
    )
    cycle_rest = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=1,
        default=Decimal("0.0"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("300"))],
        help_text="Seconds of silence after each cycle; 0 plays without end.",
    )
    start_delay = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=1,
        default=Decimal("0.0"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("120"))],
    )
    phase_step = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=3,
        default=Decimal("0.000"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("0.5"))],
        help_text="How far the second copy slips at each shift, as a fraction of a period.",
    )
    phase_hold = DjangoDB.PositiveSmallIntegerField(
        default=4, validators=[MinValueValidator(1), MaxValueValidator(64)]
    )
    phase_hold_alt = DjangoDB.PositiveSmallIntegerField(
        default=4, validators=[MinValueValidator(1), MaxValueValidator(64)]
    )
    playback_rate_b = DjangoDB.DecimalField(
        max_digits=4,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.25")), MaxValueValidator(Decimal("2.00"))],
        help_text="The second copy's rate, so the layer alternates two pitches. Empty is the first's.",
    )
    take_turns = DjangoDB.BooleanField(
        default=False,
        help_text="The copies never overlap: each waits for the other to finish, then the gap.",
    )
    turn_gap = DjangoDB.DecimalField(
        max_digits=3,
        decimal_places=1,
        default=Decimal("0.0"),
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("60"))],
        help_text="Seconds of silence between the copies' turns.",
    )

    def __str__(self):
        return f"{self.sound.pk}@{self.gain}"

    def timing(self):
        """The layer's timing, in the shape the web player reads."""
        return {
            "playback_rate": float(self.playback_rate),
            "stretch": float(self.stretch),
            "second_copy": self.second_copy,
            "repetitions": self.repetitions,
            "cycle_rest": float(self.cycle_rest),
            "start_delay": float(self.start_delay),
            "phase_step": float(self.phase_step),
            "phase_hold": self.phase_hold,
            "phase_hold_alt": self.phase_hold_alt,
            "playback_rate_b": None if self.playback_rate_b is None else float(self.playback_rate_b),
            "take_turns": self.take_turns,
            "turn_gap": float(self.turn_gap),
        }


class Cosound(DjangoDB.Model):
    layers = DjangoDB.ManyToManyField(Sound, through=SoundLayer)
    hashset = DjangoDB.CharField(max_length=64, editable=False, db_index=True)
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    hashid = DjangoDB.CharField(
        max_length=64, unique=True, editable=False, db_index=True
    )

    @classmethod
    def normalize_layers(cls, layers):
        """The layers as the hash reads them: LayerSpecs, rounded, by sound id.

        Takes LayerSpecs or the `(sound_id, gain)` pairs older callers pass.
        The sort is on the id alone and stable, as it always was, so a mix
        holding one sound twice keeps the order it was hashed in.
        """
        normalized = [LayerSpec.coerce(layer).normalized() for layer in layers]
        normalized.sort(key=lambda spec: spec.sound_id)
        return normalized

    @staticmethod
    def compute_hashid(layers):
        normalized = Cosound.normalize_layers(layers)
        key = generate_layers_string(normalized)
        hashid = hashlib.sha256(key.encode()).hexdigest()
        return hashid

    @staticmethod
    def compute_hashset(layers):
        normalized = Cosound.normalize_layers(layers)
        key = generate_layers_string(normalized, with_gain=False)
        hashset = hashlib.sha256(key.encode()).hexdigest()
        return hashset

    @classmethod
    def get_or_create_from_layers(cls, layers):
        hashid = cls.compute_hashid(layers)
        hashset = cls.compute_hashset(layers)
        normalized = cls.normalize_layers(layers)
        with transaction.atomic():
            cosound, created = cls.objects.get_or_create(
                hashid=hashid, defaults={"hashset": hashset}
            )
            if created:
                SoundLayer.objects.bulk_create(
                    [
                        SoundLayer(
                            sound_id=spec.sound_id,
                            mix=cosound,
                            gain=spec.gain,
                            **spec.timing(),
                        )
                        for spec in normalized
                    ]
                )
        return cosound

    @classmethod
    def with_sound_set(cls, sound_ids):
        """Cosounds whose layer sound set exactly matches `sound_ids` (gain-agnostic)."""
        ids = list({int(sid) for sid in sound_ids})
        if not ids:
            return cls.objects.none()
        return cls.objects.filter(hashset=cls.compute_hashset(ids))

    def layering(self) -> List["SoundLayer"]:
        return list(self.soundlayer_set.filter(sound__private_player=None).select_related("sound"))

    def as_layers(self, user=None):
        """This mix in the shape c-core-sound-player hands to the browser.

        The same dict shape library.utils.get_random_sounds builds, so any
        surface that renders the shared soundscape card can mount a stored
        cosound the way the library mounts a random one.

        `user` decides only whether each layer opens with a filled heart —
        pass the request's user wherever the card is rendered for someone, or
        leave it off and every layer reads as uncollected.
        """
        saved_ids = set()
        if user is not None and user.is_authenticated:
            listener = Listener.objects.filter(user=user).first()
            if listener is not None:
                saved_ids = set(listener.collection.values_list("id", flat=True))

        layers = (
            self.soundlayer_set.filter(sound__private_player=None)
            .select_related("sound__artist").prefetch_related("sound__tags", "sound__media_imports")
        )
        return [
            {
                **layer.sound.asLayer(with_gain=float(layer.gain)),
                "artwork_url": layer.sound.art.url if layer.sound.art else "",
                # A stored mix already carries a muted layer as gain 0, so
                # nothing here starts muted — the fader shows where it sits.
                "mute": False,
                "saved": layer.sound.pk in saved_ids,
                "flavor": layer.sound.flavor or "",
                "tags": " / ".join(layer.sound.tags.names()) or "Unknown",
                **layer.timing(),
            }
            for layer in layers
        ]

    def __str__(self):
        layers = []
        for layer in self.soundlayer_set.all():  # type: ignore
            layers.append(tuple([layer.sound.pk, layer.gain]))
        return generate_layers_string(layers)


class PredictionLayer(BaseModel):
    sound_id: int
    sound_gain: float = Field(default=1.0, ge=0.0, le=1.0)


class Prediction(BaseModel):
    layers: List[PredictionLayer] = Field(default_factory=list)
    # An operator can clear the mix without putting the player to sleep.
    # Keep that intent with this prediction, never as a fake audio layer.
    editing_empty: bool = Field(default=False, exclude_if=lambda value: not value)
    # Preserve the real layers and their fader settings while output is silent.
    paused: bool = Field(default=False, exclude_if=lambda value: not value)

    @classmethod
    def new(cls) -> "Prediction":
        return cls()

    def add_layer(self, sound_id: int, gain: float = 1.0) -> None:
        self.editing_empty = False
        self.layers.append(PredictionLayer(sound_id=sound_id, sound_gain=gain))

    def __bool__(self) -> bool:
        return bool(self.layers)

    def summary(self):
        from core.models import Sound

        response = "Prediction Summary:\n"
        for layer in self.layers:
            try:
                sound = Sound.objects.get(pk=layer.sound_id)
                response += f"- {sound.title} by {sound.artist_name} at gain {layer.sound_gain}\n"
            except Sound.DoesNotExist:
                response += f"- Sound ID {layer.sound_id} not found at gain {layer.sound_gain}\n"
        return response


class User(AbstractUser):
    email = DjangoDB.EmailField(unique=True)
    username = DjangoDB.CharField(max_length=255, unique=True)
    avatar = DjangoDB.ImageField(
        upload_to="avatars/", blank=True, null=True, max_length=255
    )
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username"]

    @property
    def avatar_url(self):
        if self.avatar:
            return self.avatar.url
        return get_random_avatar_url(self.pk)

    @property
    def is_anonymous_account(self):
        return bool(self.email) and self.email.endswith("@anon.cosound.ca")


class Listener(DjangoDB.Model):
    user = DjangoDB.OneToOneField(User, on_delete=DjangoDB.CASCADE)
    collection = DjangoDB.ManyToManyField(Sound, blank=True, related_name="saved_by")
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    def __str__(self):
        return str(self.user)

    def collected(self) -> list[Sound]:
        return list(self.collection.visible_to(self.user))


class ListenerPresence(DjangoDB.Model):
    """The most recent NFC visit by one listener at one player."""

    player = DjangoDB.ForeignKey("Player", on_delete=DjangoDB.CASCADE)
    listener = DjangoDB.ForeignKey(Listener, on_delete=DjangoDB.CASCADE)
    visited_at = DjangoDB.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        constraints = [
            DjangoDB.UniqueConstraint(
                fields=["player", "listener"], name="unique_listener_presence"
            )
        ]


class Manager(DjangoDB.Model):
    user = DjangoDB.ForeignKey(User, on_delete=DjangoDB.CASCADE)
    name = DjangoDB.CharField(max_length=255)
    logo = DjangoDB.ImageField(
        upload_to="logos/", blank=True, null=True, max_length=255
    )
    bio = DjangoDB.TextField(blank=True)
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Artist(DjangoDB.Model):
    user = DjangoDB.ForeignKey(User, on_delete=DjangoDB.SET_NULL, null=True, blank=True)
    name = DjangoDB.CharField(max_length=255)
    bio = DjangoDB.TextField(blank=True)
    url = DjangoDB.URLField(blank=True)
    avatar = DjangoDB.ImageField(
        upload_to="artist_avatars/", blank=True, null=True, max_length=255
    )
    cover = DjangoDB.ImageField(
        upload_to="artist_covers/", blank=True, null=True, max_length=255
    )
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    def singles(self) -> list["Sound"]:
        """Sounds by this artist that are not grouped into a set."""
        return list(self.sounds.filter(set__isnull=True, private_player=None))


class Set(DjangoDB.Model):
    artist = DjangoDB.ForeignKey(
        Artist, on_delete=DjangoDB.CASCADE, related_name="sets"
    )
    name = DjangoDB.CharField(max_length=255)
    bio = DjangoDB.TextField(blank=True)
    cover = DjangoDB.ImageField(
        upload_to="set_covers/", blank=True, null=True, max_length=255
    )
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Player(DjangoDB.Model):
    program = DjangoDB.OneToOneField(
        "PlayerProgram",
        on_delete=DjangoDB.PROTECT,
        related_name="player",
        blank=True,
    )
    program_effects_enabled = DjangoDB.BooleanField(
        default=True,
        verbose_name="apply program audio effects",
        help_text="Apply this program's track effects to this player. Switch off to hear the dry tracks.",
    )
    playing: Prediction = SchemaField(default=Prediction)
    playback_sync = DjangoDB.JSONField(default=dict, editable=False)
    control_mode = DjangoDB.CharField(
        max_length=9, choices=[("algorithm", "Algorithm"), ("operator", "Operator")],
        default="algorithm", db_default="algorithm", editable=False,
    )
    control_hold_until = DjangoDB.DateTimeField(null=True, blank=True, editable=False)
    stopped_mix = DjangoDB.JSONField(default=list, db_default=[], editable=False)
    output_delays_ms = DjangoDB.JSONField(default=dict, editable=False)
    mix_transition_seconds = DjangoDB.FloatField(
        default=DEFAULT_MIX_TRANSITION_SECONDS,
        db_default=DEFAULT_MIX_TRANSITION_SECONDS,
        validators=[MinValueValidator(0), MaxValueValidator(60)],
        verbose_name="mix transition duration (seconds)",
        help_text="How long this room fades to its next mix. Set 0 for an instant change, or up to 60 seconds.",
    )
    sleeping = DjangoDB.BooleanField(default=True)
    muted = DjangoDB.BooleanField(default=False, db_default=False, editable=False)
    activated_at = DjangoDB.DateTimeField(blank=True, null=True)
    manager = DjangoDB.ForeignKey(Manager, on_delete=DjangoDB.CASCADE)
    token = DjangoDB.CharField(max_length=64, unique=True, editable=False)
    name = DjangoDB.CharField(max_length=255)
    photo = DjangoDB.ImageField(
        upload_to="photos/", blank=True, null=True, max_length=255
    )
    bio = DjangoDB.TextField(blank=True)
    location = DjangoDB.CharField(max_length=255, blank=True)
    state_refresh_interval_seconds = DjangoDB.PositiveIntegerField(
        default=settings.PLAYER_STATE_REFRESH_INTERVAL_SECONDS,
        validators=[MinValueValidator(MIN_PLAYER_STATE_REFRESH_SECONDS)],
        verbose_name="fallback state poll interval (seconds)",
        help_text=(
            "How often the physical player checks for missed state changes "
            "(minimum 5). Live updates still arrive immediately."
        ),
    )
    current_exposure = DjangoDB.ForeignKey(
        "PlaybackExposure",
        on_delete=DjangoDB.SET_NULL,
        null=True,
        blank=True,
        related_name="current_for_players",
    )

    class Meta:
        constraints = [
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(state_refresh_interval_seconds__gte=5),
                name="player_state_refresh_at_least_5",
            ),
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(mix_transition_seconds__gte=0, mix_transition_seconds__lte=60),
                name="player_mix_transition_0_to_60",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def can_resume(self):
        # Older dashboard versions moved the layers into stopped_mix.
        return self.playing.paused or bool(self.stopped_mix and not self.playing)

    @property
    def output_silenced(self):
        return self.muted or self.playing.paused

    @property
    def incoming_track_seconds(self):
        # The v1 receiver uses one envelope for the whole transition, up to 60s.
        return min(60.0, self.mix_transition_seconds * 1.5)

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = using
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return
            kwargs["update_fields"] = update_fields
        if self.pk and self.program_id is not None and update_fields is not None and not {
            "playing", "program", "program_id", "muted",
        }.intersection(update_fields):
            return self._save_player(*args, **kwargs)

        # Persist the prediction and its timeline together. The row lock also
        # covers admin/Player.update callers outside the predictor's own lock,
        # so workers never publish incompatible revisions for the same room.
        with transaction.atomic(using=using):
            previous = (
                type(self).objects.using(using).select_for_update()
                .only("playing", "program_id", "playback_sync", "mix_transition_seconds", "muted")
                .filter(pk=self.pk).first()
                if self.pk else None
            )
            changed = self._prepare_playback_sync(previous, update_fields)
            if changed and update_fields is not None:
                update_fields.add("playback_sync")
            return self._save_player(*args, **kwargs)

    def _prepare_playback_sync(self, previous, update_fields):
        def gains(prediction):
            return {layer.sound_id: float(layer.sound_gain) for layer in prediction.layers}

        prior = previous.playback_sync if previous is not None else {}
        writes_playing = update_fields is None or "playing" in update_fields
        writes_program = self.program_id is None or update_fields is None or bool(
            {"program", "program_id"}.intersection(update_fields)
        )
        before = gains(previous.playing) if previous is not None else {}
        after = gains(self.playing) if writes_playing or previous is None else before
        was_muted = previous is not None and previous.muted
        muted = self.muted if update_fields is None or "muted" in update_fields else was_muted
        was_paused = previous is not None and previous.playing.paused
        paused = self.playing.paused if writes_playing else was_paused
        if prior.get("version") == 1 and before == after and muted == was_muted and paused == was_paused and (
            not writes_program or previous.program_id == self.program_id
        ):
            # A full metadata save may use a stale model instance. Preserve
            # the committed timeline instead of writing that stale copy back.
            self.playback_sync = prior
            return False

        effective_at = timezone.now().timestamp() + PLAYBACK_SYNC_LEAD_SECONDS
        previous_layers = []
        if prior.get("version") == 1:
            starts = {
                layer["sound_id"]: layer["gain"]
                for layer in prior.get("previous_layers", [])
            }
            elapsed = effective_at - prior["effective_at"]
            duration = prior["fade_seconds"]
            fraction = min(1.0, max(0.0, elapsed / duration)) if duration else float(elapsed >= 0)
            for sound_id in sorted(starts.keys() | before.keys()):
                start = starts.get(sound_id, 0.0)
                # Evaluate the outgoing envelope at its actual output level.
                # The manager's faders remain intact throughout a room mute.
                target = 0.0 if was_muted or was_paused else before.get(sound_id, 0.0)
                gain = start + (target - start) * fraction
                if gain > 0.0:
                    previous_layers.append({"sound_id": sound_id, "gain": gain})
        room = (
            previous
            if previous is not None and update_fields is not None and "mix_transition_seconds" not in update_fields
            else self
        )
        fade_seconds = room.mix_transition_seconds
        if paused and not was_paused:
            fade_seconds = PAUSE_FADE_SECONDS
        elif was_paused and (paused or not after) and prior.get("version") == 1:
            # Fader edits during a pause must not push back the silence deadline.
            fade_seconds = max(0.0, prior["effective_at"] + prior["fade_seconds"] - effective_at)
        elif after.keys() - before.keys():
            fade_seconds = room.incoming_track_seconds
        self.playback_sync = {
            "version": 1,
            "revision": str(uuid.uuid4()),
            "epoch": prior.get("epoch", effective_at),
            "effective_at": effective_at,
            "fade_seconds": fade_seconds,
            "previous_layers": previous_layers,
        }
        return True

    def _save_player(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if not update_fields:
                return
        if self.playing.editing_empty and self.control_mode != "operator":
            # Explicit return and timed expiry both release an empty draft.
            self.playing.editing_empty = False
            if update_fields is not None:
                update_fields.add("playing")
        sleeping = not self.playing and not self.playing.editing_empty
        if self.sleeping != sleeping:
            self.sleeping = sleeping
            if update_fields is not None:
                update_fields.add("sleeping")
        if sleeping and self.activated_at is not None:
            self.activated_at = None
            if update_fields is not None:
                update_fields.add("activated_at")
        if not self.token:
            self.token = secrets.token_hex(32)
            if update_fields is not None:
                update_fields.add("token")
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = using
        if update_fields is not None:
            kwargs["update_fields"] = update_fields
        program_field = self._meta.get_field("program")
        supplied_program = program_field.get_cached_value(self, default=None)
        if self.program_id is not None or supplied_program is not None:
            # Keep Django's normal unsaved-related-object validation when a
            # caller explicitly supplied an unsaved PlayerProgram.
            return super().save(*args, **kwargs)

        # New players retain the public name/bio they previously displayed.
        # A separately authored PlayerProgram keeps the shared Post draft default.
        # Both records must commit together, including when the player fails a
        # uniqueness constraint or the caller is using another database.
        created_program = None
        try:
            with transaction.atomic(using=using):
                composer_id = Manager.objects.using(using).values_list(
                    "user_id", flat=True
                ).get(pk=self.manager_id)
                shared_post = Post.objects.using(using).create(
                    title=self.name,
                    article=self.bio,
                    composer_id=composer_id,
                    publication_date=timezone.now(),
                )
                created_program = PlayerProgram.objects.using(using).create(
                    post=shared_post
                )
                self.program = created_program
                if update_fields is not None:
                    update_fields.add("program")
                return super().save(*args, **kwargs)
        except Exception:
            if created_program is not None:
                # Permit retrying this instance after its creation rolls back.
                self.program = None
            raise

    def library(self) -> List[Sound]:
        from core.eligibility import eligible_sounds

        return list(eligible_sounds(self))

    def update(self, prediction: Prediction) -> None:
        self.playing = prediction
        self.save(update_fields=["playing"])

    def announce(self, prediction: Prediction) -> None:
        print(f"New Prediction for \033[1m{self.name}\033[22m:")
        print(prediction.summary())


class SpatialRoom(DjangoDB.Model):
    """Manual placements live independently of the predictor's mix and timeline."""

    player = DjangoDB.OneToOneField(Player, on_delete=DjangoDB.CASCADE, primary_key=True)
    enabled = DjangoDB.BooleanField(default=False)
    revision = DjangoDB.PositiveBigIntegerField(default=0)
    track_positions = DjangoDB.JSONField(default=dict)
    track_motion_overrides = DjangoDB.JSONField(default=dict, blank=True)
    track_motion_starts = DjangoDB.JSONField(default=dict, blank=True)


class SpatialSpeaker(DjangoDB.Model):
    player = DjangoDB.ForeignKey(Player, on_delete=DjangoDB.CASCADE)
    instance_id = DjangoDB.UUIDField()
    channel = DjangoDB.PositiveSmallIntegerField()
    name = DjangoDB.CharField(max_length=80)
    x = DjangoDB.FloatField()
    y = DjangoDB.FloatField()
    # Keep positions across disconnects and changes of output configuration.
    linked = DjangoDB.BooleanField(default=True)
    last_seen = DjangoDB.DateTimeField(null=True)
    # Channels that feed one physical speaker share its leader's position and
    # count as a single speaker in the room mix. A leader never has a leader.
    group_leader = DjangoDB.ForeignKey(
        "self", null=True, blank=True, on_delete=DjangoDB.SET_NULL, related_name="group_members",
    )
    # An administrator can switch off channels with nothing attached, so the
    # player stops sending sound to them, with or without the room mix.
    in_use = DjangoDB.BooleanField(default=True)

    class Meta:
        constraints = [
            DjangoDB.UniqueConstraint(
                fields=("player", "instance_id", "channel"),
                name="unique_spatial_room_output",
            ),
        ]

    @property
    def output_id(self):
        return f"{self.instance_id}:{self.channel}"


class AlgorithmDecision(DjangoDB.Model):
    """One versioned predictor decision, including holds and no-action results.

    Append-only: nothing in the request path reads these rows. They exist so a
    mix that surprised the room can be explained afterwards, which is why a
    hold is recorded as faithfully as a change.
    """

    decision_id = DjangoDB.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    player = DjangoDB.ForeignKey(
        Player,
        on_delete=DjangoDB.CASCADE,
        related_name="algorithm_decisions",
    )
    policy_version = DjangoDB.CharField(max_length=64)
    configuration = DjangoDB.JSONField(default=dict)
    decided_at = DjangoDB.DateTimeField(default=timezone.now, db_index=True)
    previous_layers = DjangoDB.JSONField(default=list)
    selected_layers = DjangoDB.JSONField(default=list)
    active_listener_ids = DjangoDB.JSONField(default=list)
    input_snapshot = DjangoDB.JSONField(default=dict)
    outcome = DjangoDB.CharField(max_length=64)
    selected_score = DjangoDB.FloatField(null=True, blank=True)
    selected_action_probability = DjangoDB.FloatField(default=1.0)
    exploration = DjangoDB.BooleanField(default=False)
    trace = DjangoDB.JSONField(default=dict)

    class Meta:
        ordering = ["decided_at", "decision_id"]

    def __str__(self):
        return f"{self.player_id} {self.outcome} at {self.decided_at:%Y-%m-%d %H:%M}"


class PlaybackExposure(DjangoDB.Model):
    """A server-commanded playback interval.

    Two things depend on it. The predictor reads ``commanded_at`` to know how
    long the current mix has been up, which is what the minimum hold is
    measured against; and a Vote points at the exposure that was live when it
    was cast, so a vote can later be tied to the exact mix it was about rather
    than to whatever is playing by the time anyone looks.

    ``acknowledged_at``, ``transition_seconds`` and ``estimated_audible_at``
    are filled in only by a player confirming it has queued the mix. No such
    call exists here, so they stay null and ``last_change_at`` falls back to
    ``commanded_at``. The fields are kept so that adding the acknowledgement
    later is a pure addition.
    """

    COMMANDED = "commanded"
    PLAYER_ACKNOWLEDGED = "player_acknowledged"
    ENDED = "ended"
    FAILED = "failed"
    STATUS_CHOICES = [
        (COMMANDED, "Commanded"),
        (PLAYER_ACKNOWLEDGED, "Player acknowledged"),
        (ENDED, "Ended"),
        (FAILED, "Failed"),
    ]

    exposure_id = DjangoDB.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    player = DjangoDB.ForeignKey(
        Player,
        on_delete=DjangoDB.CASCADE,
        related_name="playback_exposures",
    )
    opening_decision = DjangoDB.OneToOneField(
        AlgorithmDecision,
        on_delete=DjangoDB.CASCADE,
        related_name="opened_exposure",
    )
    mix_key = DjangoDB.CharField(max_length=255, db_index=True)
    layers = DjangoDB.JSONField(default=list)
    commanded_at = DjangoDB.DateTimeField(default=timezone.now, db_index=True)
    acknowledged_at = DjangoDB.DateTimeField(null=True, blank=True)
    transition_seconds = DjangoDB.FloatField(null=True, blank=True)
    estimated_audible_at = DjangoDB.DateTimeField(null=True, blank=True)
    ended_at = DjangoDB.DateTimeField(null=True, blank=True)
    status = DjangoDB.CharField(
        max_length=32,
        choices=STATUS_CHOICES,
        default=COMMANDED,
    )
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["commanded_at", "exposure_id"]

    def __str__(self):
        return f"{self.player_id} {self.mix_key} ({self.status})"


def validate_authors(authors):
    """Validate embedded author credits without creating an Author model."""
    if not isinstance(authors, list):
        raise ValidationError("Authors must be a list.")

    validate_url = URLValidator()
    for index, author in enumerate(authors, start=1):
        if not isinstance(author, dict):
            raise ValidationError(f"Author {index} must be an object.")
        unknown = set(author) - {"name", "role", "url"}
        if unknown:
            raise ValidationError(
                f"Author {index} has unsupported fields: {', '.join(sorted(unknown))}."
            )
        for field in ("name", "role"):
            value = author.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValidationError(f"Author {index} requires a {field}.")
        url = author.get("url", "")
        if url:
            if not isinstance(url, str):
                raise ValidationError(f"Author {index} URL must be text.")
            try:
                validate_url(url)
            except ValidationError as error:
                raise ValidationError(f"Author {index} has an invalid URL.") from error


class Post(DjangoDB.Model):
    """Shared writing and discussion, independent of a playback source."""

    announcers_call = DjangoDB.CharField(max_length=100, default="Presenting")
    title = DjangoDB.CharField(max_length=255)
    title_font = DjangoDB.CharField(max_length=100, blank=True, default="", db_default="", verbose_name="post title font")
    title_size = DjangoDB.PositiveSmallIntegerField(
        default=44, db_default=44, validators=[MinValueValidator(24), MaxValueValidator(72)],
        verbose_name="post title size (px)", help_text="Desktop size. The title scales down on smaller screens.",
    )
    greeting_style = DjangoDB.CharField(max_length=100, default="Dear Listener")
    font_family = DjangoDB.CharField(
        max_length=100,
        default="dancing-script",
        blank=True,
        help_text="Typography available to selected elements in the post template.",
    )
    article = DjangoDB.TextField(blank=True)
    class TextAlignment(DjangoDB.TextChoices):
        LEFT = "left", "Left"
        CENTER = "center", "Center"
        RIGHT = "right", "Right"

    article_alignment = DjangoDB.CharField(
        max_length=6, choices=TextAlignment.choices, default=TextAlignment.LEFT,
        db_default="left", verbose_name="post content alignment",
    )
    greeting_alignment = DjangoDB.CharField(
        max_length=6, choices=[("left", "Greeting left, date right"), ("right", "Greeting right, date left")],
        default="left", db_default="left", verbose_name="greeting and date placement",
    )
    article_font_size = DjangoDB.PositiveSmallIntegerField(
        default=20, db_default=20, validators=[MinValueValidator(12), MaxValueValidator(48)],
        verbose_name="post content size (px)",
    )
    announcers_call_font_size = DjangoDB.PositiveSmallIntegerField(
        default=18, db_default=18, validators=[MinValueValidator(10), MaxValueValidator(40)],
        verbose_name="announcer line size (px)",
    )

    vote_heading_text = DjangoDB.CharField(max_length=100, blank=True, default="Playing now", db_default="Playing now")
    vote_heading_font = DjangoDB.CharField(max_length=100, blank=True, default="", db_default="")
    vote_heading_size = DjangoDB.PositiveSmallIntegerField(
        blank=True, null=True, validators=[MinValueValidator(10), MaxValueValidator(48)],
        verbose_name="vote heading size (px)",
        help_text="Leave blank to use the post’s announcer size.",
    )
    vote_heading_style = DjangoDB.CharField(
        max_length=6, choices=[("italic", "Italic"), ("normal", "Regular")],
        default="italic", db_default="italic",
    )

    vote_hide_playing = DjangoDB.BooleanField(
        default=False, db_default=False, verbose_name="Hide the Playing now line",
    )
    vote_hide_room_name = DjangoDB.BooleanField(
        default=False, db_default=False, verbose_name="Hide the player name under the post title",
    )
    vote_room_label = DjangoDB.CharField(
        max_length=100, blank=True, default="", db_default="", verbose_name="Custom player subtitle",
        help_text="Leave blank to use the player name. This does not change the post title.",
    )
    vote_profile_gap = DjangoDB.PositiveSmallIntegerField(
        default=8, db_default=8, validators=[MaxValueValidator(96)], verbose_name="Extra space below the sign-in row (px)",
    )
    vote_presenter_gap = DjangoDB.PositiveSmallIntegerField(
        default=8, db_default=8, validators=[MaxValueValidator(96)], verbose_name="Space from Playing now to the post title (px)",
    )
    vote_room_gap = DjangoDB.PositiveSmallIntegerField(
        default=12, db_default=12, validators=[MaxValueValidator(96)], verbose_name="Space from the post title to the player name (px)",
    )
    vote_card_gap = DjangoDB.PositiveSmallIntegerField(
        default=20, db_default=20, validators=[MaxValueValidator(96)], verbose_name="Space from the heading to the card (px)",
    )
    vote_tabs_gap = DjangoDB.PositiveSmallIntegerField(
        default=44, db_default=44, validators=[MaxValueValidator(96)], verbose_name="Space from the card to the tabs (px)",
    )

    authors = DjangoDB.JSONField(
        default=list,
        blank=True,
        validators=[validate_authors],
        help_text='A list of objects with "name", "role", and an optional "url".',
    )
    composer = DjangoDB.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=DjangoDB.PROTECT,
        related_name="composed_posts",
    )
    slug = DjangoDB.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    publication_date = DjangoDB.DateTimeField(blank=True, null=True)
    created_at = DjangoDB.DateTimeField(auto_now_add=True)
    updated_at = DjangoDB.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-publication_date", "-created_at"]

    def __str__(self):
        return self.title

    @property
    def font_css_stack(self):
        return article_font_css_stack(self.font_family)

    @property
    def title_font_css_stack(self):
        return article_font_css_stack(self.title_font)

    @property
    def vote_heading_font_css_stack(self):
        return article_font_css_stack(self.vote_heading_font) if self.vote_heading_font else self.font_css_stack

    @property
    def vote_heading_display_size(self):
        return self.vote_heading_size or self.announcers_call_font_size


class PlayerProgram(DjangoDB.Model):
    """A player's post, selectable sounds, and playback policy."""

    post = DjangoDB.ForeignKey(
        Post,
        on_delete=DjangoDB.PROTECT,
        related_name="player_programs",
    )
    collection = DjangoDB.ManyToManyField(Sound, blank=True)
    track_motion_defaults = DjangoDB.JSONField(default=dict, blank=True)
    algorithm_refresh_interval_seconds = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_REFRESH_INTERVAL_SECONDS,
        validators=[MinValueValidator(MIN_ALGORITHM_REFRESH_SECONDS)],
        verbose_name="refresh interval (seconds)",
        help_text="How often the server re-runs this program's algorithm (minimum 5).",
    )
    algorithm_min_layers = DjangoDB.PositiveSmallIntegerField(
        default=settings.COSOUND_MIN_LAYERS,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ALGORITHM_LAYERS)],
        verbose_name="minimum layers",
        help_text="Minimum number of sounds in a generated mix.",
    )
    algorithm_max_layers = DjangoDB.PositiveSmallIntegerField(
        default=settings.COSOUND_MAX_LAYERS,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ALGORITHM_LAYERS)],
        verbose_name="maximum layers",
        help_text=(
            "Maximum number of sounds in a generated mix. Larger values make "
            "the initial candidate search grow quickly."
        ),
    )
    algorithm_active_listener_minutes = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_ACTIVE_LISTENER_MINUTES,
        validators=[MinValueValidator(1)],
        verbose_name="active listener window (minutes)",
        help_text="A listener's visits or votes influence the mix for this long.",
    )
    algorithm_sleep_after_minutes = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_SLEEP_AFTER_MINUTES,
        validators=[MinValueValidator(1)],
        verbose_name="sleep after (minutes)",
        help_text="Put this program's player to sleep after this much inactivity.",
    )
    algorithm_minimum_hold_seconds = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_MINIMUM_HOLD_SECONDS,
        verbose_name="minimum hold (seconds)",
        help_text="Keep a selected mix for at least this long before reconsidering it.",
    )
    algorithm_maximum_stay_seconds = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_MAX_STAY_SECONDS,
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        verbose_name="maximum stay (seconds)",
        help_text="Force eventual rotation after this long. Leave blank for no limit.",
    )
    algorithm_disagreement_penalty = DjangoDB.FloatField(
        default=settings.COSOUND_DISAGREEMENT_PENALTY,
        validators=[MinValueValidator(0.0)],
        verbose_name="disagreement penalty",
        help_text="Higher values favor consensus over mixes that split the room.",
    )
    algorithm_exploration_probability = DjangoDB.FloatField(
        default=settings.COSOUND_EXPLORATION_PROBABILITY,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        verbose_name="exploration probability",
        help_text="Chance of trying another highly ranked mix, from 0 to 1.",
    )
    algorithm_exploration_size = DjangoDB.PositiveIntegerField(
        default=settings.COSOUND_EXPLORATION_SIZE,
        validators=[MinValueValidator(1)],
        verbose_name="exploration pool size",
        help_text="Number of top-ranked candidates that exploration may choose from.",
    )
    baseline = DjangoDB.ForeignKey(
        Sound,
        on_delete=DjangoDB.SET_NULL,
        null=True,
        blank=True,
        related_name="baseline_programs",
        verbose_name="baseline",
        help_text=(
            "Optional fallback when no listener evidence or valid mix exists. "
            "The baseline must also be in this program's sound collection."
        ),
    )
    reverb_send_percent = DjangoDB.PositiveSmallIntegerField(
        default=100,
        validators=[MaxValueValidator(100)],
        verbose_name="default reverb send (%)",
        help_text="Amount sent to the player's reverb for tracks without an override. 0 is dry and 100 uses the full send.",
    )
    chime = DjangoDB.FileField(
        upload_to=chime_upload_path,
        blank=True,
        max_length=255,
        validators=[
            FileExtensionValidator(
                allowed_extensions=["wav", "flac", "ogg", "mp3", "aif", "aiff"]
            ),
            validate_chime,
        ],
        verbose_name="vote confirmation chime",
        help_text=(
            "Played by this program's player when a listener vote is received. "
            "Maximum 5 seconds and 5 MB. Supported formats: WAV, FLAC, OGG, "
            "MP3, and AIFF."
        ),
    )
    chime_volume = DjangoDB.FloatField(
        default=settings.COSOUND_CHIME_VOLUME,
        validators=[MinValueValidator(0.0), MaxValueValidator(1.0)],
        verbose_name="chime volume",
        help_text=(
            "How loud the chime is against the mix it interrupts, from 0 to 1. "
            "The player matches it to the running loudness of whatever it is "
            "already playing, so one setting sounds the same in a sparse mix "
            "and a dense one. 0.25 is level with the soundscape, 1.0 is four "
            "times its level and carries over everything, and 0 silences it."
        ),
    )

    class Meta:
        ordering = ["-post__publication_date", "-post__created_at"]
        constraints = [
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(reverb_send_percent__lte=100),
                name="playerprogram_reverb_send_range",
            ),
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(algorithm_refresh_interval_seconds__gte=5),
                name="playerprogram_algorithm_refresh_at_least_5",
            ),
            DjangoDB.CheckConstraint(
                condition=(
                    DjangoDB.Q(algorithm_min_layers__gte=1)
                    & DjangoDB.Q(algorithm_min_layers__lte=MAX_ALGORITHM_LAYERS)
                    & DjangoDB.Q(algorithm_max_layers__gte=1)
                    & DjangoDB.Q(algorithm_max_layers__lte=MAX_ALGORITHM_LAYERS)
                    & DjangoDB.Q(
                        algorithm_min_layers__lte=DjangoDB.F(
                            "algorithm_max_layers"
                        )
                    )
                ),
                name="playerprogram_algorithm_layer_range",
            ),
            DjangoDB.CheckConstraint(
                condition=(
                    DjangoDB.Q(algorithm_active_listener_minutes__gte=1)
                    & DjangoDB.Q(
                        algorithm_sleep_after_minutes__gte=DjangoDB.F(
                            "algorithm_active_listener_minutes"
                        )
                    )
                ),
                name="playerprogram_algorithm_listener_windows",
            ),
            DjangoDB.CheckConstraint(
                condition=(
                    DjangoDB.Q(algorithm_maximum_stay_seconds__isnull=True)
                    | (
                        DjangoDB.Q(algorithm_maximum_stay_seconds__gte=1)
                        & DjangoDB.Q(
                            algorithm_maximum_stay_seconds__gte=DjangoDB.F(
                                "algorithm_minimum_hold_seconds"
                            )
                        )
                    )
                ),
                name="playerprogram_algorithm_stay_after_hold",
            ),
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(algorithm_disagreement_penalty__gte=0),
                name="playerprogram_algorithm_nonnegative_penalty",
            ),
            DjangoDB.CheckConstraint(
                condition=(
                    DjangoDB.Q(algorithm_exploration_probability__gte=0)
                    & DjangoDB.Q(algorithm_exploration_probability__lte=1)
                ),
                name="playerprogram_algorithm_probability_range",
            ),
            DjangoDB.CheckConstraint(
                condition=DjangoDB.Q(algorithm_exploration_size__gte=1),
                name="playerprogram_algorithm_exploration_size",
            ),
            DjangoDB.CheckConstraint(
                condition=(
                    DjangoDB.Q(chime_volume__gte=0)
                    & DjangoDB.Q(chime_volume__lte=1)
                ),
                name="playerprogram_chime_volume_range",
            ),
        ]

    def __str__(self):
        return str(self.post)

    def clean(self):
        super().clean()
        errors = {}
        if (
            self.algorithm_min_layers is not None
            and self.algorithm_max_layers is not None
            and self.algorithm_min_layers > self.algorithm_max_layers
        ):
            errors["algorithm_max_layers"] = (
                "Maximum layers cannot be lower than minimum layers."
            )
        maximum_stay = self.algorithm_maximum_stay_seconds
        if (
            maximum_stay is not None
            and self.algorithm_minimum_hold_seconds is not None
            and maximum_stay < self.algorithm_minimum_hold_seconds
        ):
            errors["algorithm_maximum_stay_seconds"] = (
                "Maximum stay cannot be shorter than the minimum hold."
            )
        if (
            self.algorithm_active_listener_minutes is not None
            and self.algorithm_sleep_after_minutes is not None
            and self.algorithm_sleep_after_minutes
            < self.algorithm_active_listener_minutes
        ):
            errors["algorithm_sleep_after_minutes"] = (
                "Sleep time cannot be shorter than the active listener window."
            )
        if (
            self.algorithm_disagreement_penalty is not None
            and not math.isfinite(self.algorithm_disagreement_penalty)
        ):
            errors["algorithm_disagreement_penalty"] = "Enter a finite number."
        if (
            self.algorithm_exploration_probability is not None
            and not math.isfinite(self.algorithm_exploration_probability)
        ):
            errors["algorithm_exploration_probability"] = "Enter a finite number."
        if self.chime_volume is not None and not math.isfinite(self.chime_volume):
            errors["chime_volume"] = "Enter a finite number."
        if self.baseline_id is not None:
            submitted_ids = getattr(self, "_submitted_collection_sound_ids", None)
            if submitted_ids is not None:
                in_collection = self.baseline_id in submitted_ids
            else:
                using = self._state.db or router.db_for_read(
                    type(self),
                    instance=self,
                )
                in_collection = bool(
                    self.pk
                    and type(self)
                    .objects.using(using)
                    .filter(
                        pk=self.pk,
                        collection__pk=self.baseline_id,
                    )
                    .exists()
                )
            if not in_collection:
                errors["baseline"] = (
                    "The baseline must be in this program's sound collection."
                )
        if errors:
            raise ValidationError(errors)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        if "chime" in field_names:
            value = values[field_names.index("chime")]
            instance._loaded_chime_name = value or ""
        return instance

    def refresh_from_db(self, using=None, fields=None, **kwargs):
        if fields is not None:
            fields = tuple(fields)
        result = super().refresh_from_db(using=using, fields=fields, **kwargs)
        if fields is None or "chime" in fields:
            self._loaded_chime_name = self.chime.name if self.chime else ""
        return result

    def save(self, *args, **kwargs):
        """Serialize chime updates and preserve untouched values from stale forms."""
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = using
        if self._state.adding or self.pk is None:
            result = super().save(*args, **kwargs)
            self._loaded_chime_name = self.chime.name if self.chime else ""
            return result

        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = frozenset(update_fields)
            kwargs["update_fields"] = update_fields
        if update_fields is not None and "chime" not in update_fields:
            return super().save(*args, **kwargs)

        # The chime signal reads the previous storage key before saving and
        # removes it after commit. Keep that read and write behind one row lock;
        # otherwise two concurrent replacements can both observe the same old
        # key and leave whichever new upload loses the database race orphaned.
        with transaction.atomic(using=using):
            locked = (
                type(self)
                .objects.using(using)
                .select_for_update()
                .only("pk", "chime")
                .get(pk=self.pk)
            )
            database_name = locked.chime.name if locked.chime else ""
            current_name = self.chime.name if self.chime else ""
            loaded_name = getattr(self, "_loaded_chime_name", None)
            newly_uploaded = bool(
                self.chime
                and not getattr(self.chime, "_committed", True)
            )
            if (
                loaded_name is not None
                and not newly_uploaded
                and current_name == loaded_name
                and database_name != current_name
            ):
                # The caller changed another field on an instance loaded before
                # a concurrent chime update. Do not restore its stale file key.
                self.chime = database_name

            result = super().save(*args, **kwargs)
            self._loaded_chime_name = self.chime.name if self.chime else ""
            return result

    @property
    def chime_version(self):
        """Stable cache identity that changes with every managed upload."""
        if not self.chime:
            return ""
        return hashlib.sha256(self.chime.name.encode("utf-8")).hexdigest()

    def get_absolute_url(self):
        try:
            player = self.player
        except Player.DoesNotExist:
            return reverse("vote:vote", urlconf="config.urls")
        return vote_url(None, player)


class ProgramTrackReverb(DjangoDB.Model):
    """How much of one sound this program sends to the player's reverb."""

    program = DjangoDB.ForeignKey(
        PlayerProgram, on_delete=DjangoDB.CASCADE, related_name="track_reverb_overrides",
    )
    sound = DjangoDB.ForeignKey(Sound, on_delete=DjangoDB.CASCADE)
    send_percent = DjangoDB.PositiveSmallIntegerField(
        validators=[MaxValueValidator(100)],
        verbose_name="reverb send (%)",
    )

    class Meta:
        verbose_name = "track reverb override"
        constraints = [
            DjangoDB.UniqueConstraint(fields=["program", "sound"], name="unique_program_track_reverb"),
            DjangoDB.CheckConstraint(condition=DjangoDB.Q(send_percent__lte=100), name="track_reverb_send_range"),
        ]

    def __str__(self):
        return f"{self.sound} ({self.send_percent}%)"


class Comment(DjangoDB.Model):
    """A listener's single, permanent response to a post."""

    post = DjangoDB.ForeignKey(
        Post,
        on_delete=DjangoDB.CASCADE,
        related_name="comments",
    )
    user = DjangoDB.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=DjangoDB.CASCADE,
        related_name="comments",
    )
    body = DjangoDB.TextField(max_length=2000)
    created_at = DjangoDB.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            DjangoDB.UniqueConstraint(
                fields=["post", "user"],
                name="unique_comment_per_user_post",
            )
        ]

    def __str__(self):
        return f"{self.user} on {self.post}"
