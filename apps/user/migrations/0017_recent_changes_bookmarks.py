# Generated for recent-changes filter bookmarks and highlight rules (ADR 0067).

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("user", "0015_watch_expires_at"),
    ]

    operations = [
        migrations.CreateModel(
            name="RecentChangesBookmark",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("name", models.CharField(max_length=100)),
                ("query", models.CharField(blank=True, default="", max_length=2000)),
                (
                    "highlight_field",
                    models.CharField(
                        blank=True,
                        choices=[
                            ("title", "Title"),
                            ("namespace", "Namespace"),
                            ("tag", "Tag"),
                        ],
                        default="",
                        max_length=16,
                    ),
                ),
                (
                    "highlight_pattern",
                    models.CharField(blank=True, default="", max_length=255),
                ),
                (
                    "highlight_css_class",
                    models.CharField(blank=True, default="", max_length=64),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="recent_changes_bookmarks",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "Recent changes bookmark",
                "verbose_name_plural": "Recent changes bookmarks",
                "ordering": ["name", "pk"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user", "name"),
                        name="uniq_user_recent_changes_bookmark_name",
                    )
                ],
            },
        ),
    ]
