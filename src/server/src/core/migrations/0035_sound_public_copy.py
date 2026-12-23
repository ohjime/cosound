from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("core", "0034_sound_created_by")]

    operations = [
        migrations.AddField(
            model_name="sound",
            name="public_copy",
            field=models.OneToOneField(
                blank=True, editable=False, null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="private_original", to="core.sound",
            ),
        ),
    ]
