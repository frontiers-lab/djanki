import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0015_watch_expires_at"),
    ]

    operations = [
        migrations.CreateModel(
            name="UserTOTP",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("secret", models.CharField(max_length=64)),
                ("confirmed_at", models.DateTimeField(blank=True, null=True)),
                ("recovery_code_hashes", models.JSONField(blank=True, default=list)),
                (
                    "last_used_step",
                    models.BigIntegerField(
                        blank=True,
                        help_text="Last accepted TOTP time step, used to reject a replayed code.",
                        null=True,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="totp",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "User TOTP enrollment",
                "verbose_name_plural": "User TOTP enrollments",
            },
        ),
    ]
