from django.db import migrations, models
from django.db.models import F


def mark_hidden_as_viewed(apps, schema_editor):
    """An alert dismissed under the old model was seen by someone, so it counts as viewed."""
    Alert = apps.get_model("tracker", "Alert")
    Alert.objects.filter(hidden_at__isnull=False).update(viewed_at=F("hidden_at"))


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0021_ticket_working_directory"),
    ]

    operations = [
        migrations.RenameField(
            model_name="alert",
            old_name="dismissed_at",
            new_name="hidden_at",
        ),
        migrations.AddField(
            model_name="alert",
            name="viewed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(mark_hidden_as_viewed, migrations.RunPython.noop),
    ]
