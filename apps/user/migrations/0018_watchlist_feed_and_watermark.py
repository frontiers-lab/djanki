# Generated for the watchlist finishing work (ADR 0068).

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0015_watch_expires_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="userpreferences",
            name="watchlist_last_visit",
            field=models.DateTimeField(
                blank=True,
                help_text="When the reader last marked the watchlist seen.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="userpreferences",
            name="watchlist_feed_token_hash",
            field=models.CharField(
                blank=True,
                db_index=True,
                default="",
                help_text="SHA-256 hex digest of the private watchlist feed token.",
                max_length=64,
            ),
        ),
    ]
