"""DB-backed blacklists and the manage_site_config permission (issue #27).

The three blacklist text fields start from the operator's environment
settings when those are present at migrate time, so an existing deployment
keeps its patterns visible (and editable) in the native governance UI. The
environment layer remains unioned at runtime regardless; see
``apps.core.services.blacklists``.
"""

from django.conf import settings
from django.db import migrations, models


def seed_blacklists_from_environment(apps, schema_editor):
    """Copy env-configured blacklist patterns into the singleton row."""
    SiteConfig = apps.get_model("core", "SiteConfig")
    values = {
        "title_blacklist": getattr(settings, "DJANKI_TITLE_BLACKLIST", "") or "",
        "username_blacklist": getattr(settings, "DJANKI_USERNAME_BLACKLIST", "") or "",
        "spam_blacklist": getattr(settings, "DJANKI_SPAM_BLACKLIST", "") or "",
    }
    if any(values.values()):
        SiteConfig.objects.update_or_create(pk=1, defaults=values)


def clear_seeded_blacklists(apps, schema_editor):
    """Blank the DB blacklist fields when reversing this migration."""
    SiteConfig = apps.get_model("core", "SiteConfig")
    SiteConfig.objects.filter(pk=1).update(
        title_blacklist="",
        username_blacklist="",
        spam_blacklist="",
    )


class Migration(migrations.Migration):
    """Add blacklist fields and the site-configuration management right."""

    dependencies = [
        ("core", "0017_run_maintenance_permission"),
    ]

    operations = [
        migrations.AddField(
            model_name="siteconfig",
            name="spam_blacklist",
            field=models.TextField(
                blank=True,
                default="",
                help_text="One case-insensitive regex per line, matched against external URLs.",
            ),
        ),
        migrations.AddField(
            model_name="siteconfig",
            name="title_blacklist",
            field=models.TextField(
                blank=True,
                default="",
                help_text="One case-insensitive regex per line, matched against page titles.",
            ),
        ),
        migrations.AddField(
            model_name="siteconfig",
            name="username_blacklist",
            field=models.TextField(
                blank=True,
                default="",
                help_text="One case-insensitive regex per line, matched against account names.",
            ),
        ),
        migrations.AlterModelOptions(
            name="siteconfig",
            options={
                "permissions": [
                    ("read", "Can read content"),
                    ("edit_interface", "Can edit interface"),
                    ("edit_content_model", "Can edit content models"),
                    ("import_data", "Can import data"),
                    ("export_data", "Can export data"),
                    ("run_maintenance", "Can run maintenance actions"),
                    ("manage_site_config", "Can manage site configuration and blacklists"),
                ],
                "verbose_name": "Site configuration",
                "verbose_name_plural": "Site configuration",
            },
        ),
        migrations.RunPython(
            seed_blacklists_from_environment,
            clear_seeded_blacklists,
        ),
    ]
