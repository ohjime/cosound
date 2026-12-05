from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0021_spatial_speaker_in_use")]

    operations = [
        migrations.AddField(
            model_name=model,
            name=name,
            field=models.JSONField(default=dict, blank=True),
        )
        for model, name in [
            ("playerprogram", "track_motion_defaults"),
            ("spatialroom", "track_motion_overrides"),
            ("spatialroom", "track_motion_starts"),
        ]
    ]
