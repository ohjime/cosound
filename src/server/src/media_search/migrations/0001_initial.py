import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [("core", "0033_player_muted")]
    operations = [
        migrations.CreateModel(
            name="FreesoundConnection",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("access_token", models.TextField(editable=False)),
                ("refresh_token", models.TextField(editable=False)),
                ("expires_at", models.DateTimeField(editable=False)),
            ],
            options={"verbose_name_plural": "Freesound connection"},
        ),
        migrations.CreateModel(
            name="MediaImport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("provider", models.CharField(max_length=16)),
                ("provider_id", models.CharField(max_length=64)),
                ("source_url", models.URLField(max_length=2048)),
                ("creator", models.CharField(max_length=255)),
                ("license", models.CharField(max_length=16, verbose_name="licence")),
                ("license_url", models.URLField(max_length=255, verbose_name="licence URL")),
                ("attribution", models.TextField()),
                ("imported_at", models.DateTimeField(auto_now_add=True)),
                ("sound", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL,
                                            related_name="media_imports", to="core.sound")),
            ],
        ),
    ]
