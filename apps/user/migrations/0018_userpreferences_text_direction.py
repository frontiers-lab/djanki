# Generated for the right-to-left layout preference (ADR 0072).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0015_watch_expires_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="userpreferences",
            name="text_direction",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Empty follows the interface language; ltr or rtl overrides it.",
                max_length=8,
            ),
        ),
    ]
