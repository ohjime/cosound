from django import forms
from django_file_form.widgets import UploadWidget


class AudioUploadWidget(UploadWidget):
    """Custom upload widget that displays an audio player for existing files."""

    template_name = "admin/audio_upload_widget.html"


class ReverbPercentWidget(forms.NumberInput):
    input_type = "range"
    template_name = "admin/reverb_percent.html"

    def __init__(self, attrs=None):
        super().__init__({
            "min": 0, "max": 100, "step": 1,
            "oninput": "this.nextElementSibling.value = this.value + '%'",
            **(attrs or {}),
        })
