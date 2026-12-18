from django.db import models


class MediaImport(models.Model):
    # Keep the licence history even if the manager removes the sound later.
    sound = models.ForeignKey(
        "core.Sound", related_name="media_imports", on_delete=models.SET_NULL, null=True,
    )
    provider = models.CharField(max_length=16)
    provider_id = models.CharField(max_length=64)
    source_url = models.URLField(max_length=2048)
    creator = models.CharField(max_length=255)
    license = models.CharField("licence", max_length=16)
    license_url = models.URLField("licence URL", max_length=255)
    attribution = models.TextField()
    imported_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.provider} {self.provider_id} ({self.license})"


class FreesoundConnection(models.Model):
    """One account for the installation. Never include credentials in forms."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    access_token = models.TextField(editable=False)
    refresh_token = models.TextField(editable=False)
    expires_at = models.DateTimeField(editable=False)

    class Meta:
        verbose_name_plural = "Freesound connection"

    def __str__(self):
        return "CoSound’s Freesound account"
