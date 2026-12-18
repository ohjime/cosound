from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def record_known_creators(apps, schema_editor):
    """Only the manager can create a player's sounds, and an artist their own.

    Bulk updates leave updated_at alone, so no player plans again. Sounds staff
    added in the admin keep no creator.
    """
    Sound = apps.get_model("core", "Sound")
    Player = apps.get_model("core", "Player")
    Artist = apps.get_model("core", "Artist")
    for player_id, user_id in Player.objects.filter(private_sounds__isnull=False).values_list(
        "pk", "manager__user_id",
    ).distinct():
        Sound.objects.filter(private_player_id=player_id, created_by=None).update(created_by_id=user_id)
    for artist_id, user_id in Artist.objects.exclude(user=None).values_list("pk", "user_id"):
        Sound.objects.filter(private_player=None, artist_id=artist_id, created_by=None).update(created_by_id=user_id)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0033_player_muted"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="sound",
            name="created_by",
            field=models.ForeignKey(
                blank=True, editable=False, null=True,
                help_text="The account that uploaded this sound. Empty when that was never recorded.",
                on_delete=django.db.models.deletion.SET_NULL, related_name="created_sounds",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(record_known_creators, migrations.RunPython.noop),
    ]
