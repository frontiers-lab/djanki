# Generated for watchlist raw editing and expiry (ADR 0046).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0014_partial_blocks"),
    ]

    operations = [
        migrations.AddField(
            model_name="watch",
            name="expires_at",
            field=models.DateTimeField(
                blank=True,
                help_text="When this watch stops counting; null means it never expires.",
                null=True,
            ),
        ),
    ]
