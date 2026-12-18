from django_file_form.model_admin import FileFormAdmin
from django_file_form.forms import FileFormMixin, UploadedFileField
from django import forms
from django.forms import ModelForm
from django.urls import reverse_lazy
from taggit.models import Tag
from unfold.widgets import UnfoldAdminSelect2MultipleWidget
from core.widgets import AudioUploadWidget, ReverbPercentWidget
from core.models import Comment, Player, PlayerProgram, Post, ProgramTrackReverb, Sound, User
from core.fonts import article_font_choices
from core.post_widgets import AuthorsWidget, EasyMDEWidget


class SoundForm(FileFormMixin, ModelForm):
    file = UploadedFileField(widget=AudioUploadWidget)
    tags = forms.ModelMultipleChoiceField(
        queryset=Tag.objects.all(),
        required=False,
        widget=UnfoldAdminSelect2MultipleWidget,
    )

    class Meta:
        model = Sound
        fields = ["file", "title", "artist", "published", "set", "art", "flavor", "tags"]

    readonly_fields = ["timestamp"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, s3_upload_dir="sounds", **kwargs)
        if self.instance.pk:
            self.fields["tags"].initial = self.instance.tags.all()
        else:
            # Staff adding a sound here are the reviewers, so theirs start
            # cleared. The model's default (unpublished) is for artist uploads.
            self.fields["published"].initial = True

    def _save_m2m(self):
        super()._save_m2m()
        self.instance.tags.set(self.cleaned_data.get("tags", []))


class UserAvatarForm(FileFormMixin, ModelForm):
    avatar = UploadedFileField(required=False)

    class Meta:
        model = User
        fields = ["avatar"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, s3_upload_dir="avatars", **kwargs)


class PlayerForm(ModelForm):
    class Meta:
        model = Player
        fields = "__all__"
        widgets = {"bio": EasyMDEWidget({"data-player-bio": "true"})}
        help_texts = {
            "mix_transition_seconds": (
                "Gain changes and resume use this duration. Adding a new track takes 1.5 times as long, "
                "up to 60 seconds. Set 0 for instant changes. Pause always takes 3 seconds."
            ),
            "bio": "Shown in the voting page’s About tab. Use the editor buttons to add an image by HTTPS URL, a YouTube video, or a direct MP4/WebM link.",
        }


POST_TYPOGRAPHY_FIELDS = (
    "title_font", "title_size", "article_alignment", "greeting_alignment", "article_font_size", "announcers_call_font_size",
)


VOTE_SPACING_FIELDS = (
    "vote_profile_gap", "vote_presenter_gap", "vote_room_gap", "vote_card_gap", "vote_tabs_gap",
)

class PostForm(forms.ModelForm):
    font_family = forms.ChoiceField(
        label="Post font",
        required=False,
        help_text="Used for selected elements in the article layout.",
    )
    title_font = forms.ChoiceField(label="Post title font", required=False)
    vote_heading_font = forms.ChoiceField(label="Vote heading font", required=False)
    authors = forms.JSONField(
        required=False,
        initial=list,
        help_text=(
            "Add each author and their role. The URL is optional and can go "
            "straight to the author's own page — their site, a profile, a "
            "label — rather than anything hosted here. The credit opens it in "
            "a new tab, so the post keeps playing behind it."
        ),
        widget=AuthorsWidget,
    )

    class Meta:
        model = Post
        fields = "__all__"
        widgets = {"article": EasyMDEWidget({"data-post-preview-url": reverse_lazy("admin:core_post_preview")})}
        help_texts = {
            "vote_heading_text": "Shown above the post title on the voting page. Leave blank to use Playing now.",
            "article": (
                "Markdown. External links open in a new tab. In Explore, link "
                "to a featured layer using [the rain](#layer-2) or "
                "[the rain](#layer-rain-on-tin). Layer links select that layer "
                "in the fixed mix; links without a matching layer render as text."
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in (*POST_TYPOGRAPHY_FIELDS, *VOTE_SPACING_FIELDS):
            self.fields[field].required = False
        greeting = self.fields["greeting_alignment"]
        greeting.choices = self.instance._meta.get_field("greeting_alignment").choices
        if self.instance.greeting_alignment not in {"left", "right"}:
            self.initial["greeting_alignment"] = "left"
        if self.instance.publication_date:
            self.fields["article"].widget.attrs["data-post-preview-date"] = self.instance.publication_date.isoformat()
        choices = article_font_choices()
        selected_font = (
            self.data.get("font_family")
            if self.is_bound
            else getattr(self.instance, "font_family", "")
        )
        if selected_font and selected_font not in dict(choices):
            choices.append(
                (
                    selected_font,
                    f"{selected_font} (missing — using Tailwind Sans)",
                )
            )
        self.fields["font_family"].choices = choices
        title_choices = article_font_choices()
        title_font = self.data.get("title_font") if self.is_bound else self.instance.title_font
        if title_font and title_font not in dict(title_choices):
            title_choices.append((title_font, f"{title_font} (missing — using Tailwind Sans)"))
        self.fields["title_font"].choices = title_choices
        vote_font = self.data.get("vote_heading_font") if self.is_bound else self.instance.vote_heading_font
        vote_choices = [("", "Same as post font")] + [(key, label) for key, label in choices if key]
        if vote_font and vote_font not in dict(vote_choices):
            vote_choices.append((vote_font, f"{vote_font} (missing — using Tailwind Sans)"))
        self.fields["vote_heading_font"].choices = vote_choices
        self.fields["vote_heading_style"].required = False


    def clean(self):
        cleaned = super().clean()
        for field in (*POST_TYPOGRAPHY_FIELDS, *VOTE_SPACING_FIELDS):
            if field in cleaned and (cleaned[field] is None or (cleaned[field] == "" and field != "title_font")):
                cleaned[field] = getattr(self.instance, field)
        if "title_font" not in self.data:
            cleaned["title_font"] = self.instance.title_font
        if cleaned.get("greeting_alignment") not in {"left", "right"}:
            cleaned["greeting_alignment"] = "left"
        if "vote_heading_text" not in self.data and not cleaned.get("vote_heading_text"):
            cleaned["vote_heading_text"] = self.instance.vote_heading_text
        if not cleaned.get("vote_heading_style"):
            cleaned["vote_heading_style"] = self.instance.vote_heading_style
        return cleaned

    def clean_authors(self):
        return self.cleaned_data.get("authors") or []


class PostPreviewForm(forms.ModelForm):
    class Meta:
        model = Post
        fields = ["title", "title_font", "title_size", "article", "font_family", "greeting_style", "article_alignment",
                  "greeting_alignment", "article_font_size", "publication_date"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in ("greeting_style", "title", "title_size"):
            self.fields[field].required = False

    def clean_title_size(self):
        return self.cleaned_data.get("title_size") or 44


class ProgramTrackReverbForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sound"].queryset = Sound.objects.filter(private_player=None)

    send_percent = forms.IntegerField(
        min_value=0, max_value=100, initial=0, label="Reverb (%)", widget=ReverbPercentWidget,
    )

    class Meta:
        model = ProgramTrackReverb
        fields = ["sound", "send_percent"]
        labels = {"sound": "Track"}


class PlayerProgramForm(FileFormMixin, forms.ModelForm):
    chime = UploadedFileField(
        required=False,
        widget=AudioUploadWidget,
        accept=".wav,.flac,.ogg,.mp3,.aif,.aiff",
        label="Vote confirmation chime",
        help_text=(
            "Maximum 5 seconds and 5 MB. Supported formats: WAV, FLAC, OGG, "
            "MP3, and AIFF."
        ),
    )

    class Meta:
        model = PlayerProgram
        widgets = {"reverb_send_percent": ReverbPercentWidget}
        labels = {"reverb_send_percent": "Default track reverb (%)"}
        fields = [
            "post",
            "collection",
            "chime",
            "chime_volume",
            "reverb_send_percent",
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
        ]

    def __init__(self, *args, **kwargs):
        # Deliberately no s3_upload_dir: the chime uploads through the
        # same-origin TUS endpoint rather than straight to S3 from the browser.
        # A direct upload needs the bucket to grant CORS to this admin's origin,
        # and it buys nothing here — the chime is capped at 5 MB and has to
        # reach Python anyway for validate_chime, so the direct route only
        # downloaded the object straight back out of S3 to inspect it. Django
        # now validates the staged file and writes the accepted bytes to their
        # permanent chimes/ key through the default storage.
        super().__init__(*args, **kwargs)

        for key in ("baseline", "collection"):
            self.fields[key].queryset = Sound.objects.filter(private_player=None)

    def clean(self):
        cleaned_data = super().clean()
        collection = cleaned_data.get("collection")
        if collection is not None:
            self.instance._submitted_collection_sound_ids = {
                sound.pk for sound in collection
            }
        return cleaned_data


class CommentForm(forms.ModelForm):
    body = forms.CharField(
        max_length=2000,
        error_messages={"required": "Write a comment before posting."},
        widget=forms.Textarea(
            attrs={
                "class": "textarea textarea-bordered h-28 w-full resize-y",
                "maxlength": 2000,
                "placeholder": "Share what you heard, noticed, or felt…",
                "required": True,
                "aria-label": "Your comment",
            }
        ),
    )

    class Meta:
        model = Comment
        fields = ["body"]

    def clean_body(self):
        body = self.cleaned_data["body"].strip()
        if not body:
            raise forms.ValidationError("Write a comment before posting.")
        return body
