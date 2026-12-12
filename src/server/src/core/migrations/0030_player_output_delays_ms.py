from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0029_post_title_typography")]
    operations = [
        migrations.AddField(model_name="player", name="output_delays_ms",
                            field=models.JSONField(default=dict, editable=False)),
    ]
