"""App configuration for the abuse-filter app.

The app registers both typed-hook listeners and the cache-invalidation receivers
once Django has loaded every model. Registration uses the shared
``hook_registry`` directly: these are in-tree domain listeners, not plugins.
"""

from __future__ import annotations

from django.apps import AppConfig
from django.db.models.signals import post_delete, post_save


class AbuseConfig(AppConfig):
    """Wire abuse-filter evaluation into the revision lifecycle."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.abuse"
    verbose_name = "Abuse filters"

    def ready(self) -> None:
        """Register revision hooks and definition-cache invalidation."""
        from common.hooks import hook_registry

        from .models import AbuseFilter
        from .services.evaluation import (
            apply_revision_after_create,
            evaluate_revision_before_create,
        )
        from .services.filters import invalidate_on_filter_delete, invalidate_on_filter_save

        hook_registry.register(
            "revision.before_create",
            "abuse.evaluate",
            evaluate_revision_before_create,
            plugin="abuse",
        )
        hook_registry.register(
            "revision.after_create",
            "abuse.apply_tags",
            apply_revision_after_create,
            plugin="abuse",
        )
        post_save.connect(
            invalidate_on_filter_save,
            sender=AbuseFilter,
            dispatch_uid="abuse.filter.invalidate.save",
        )
        post_delete.connect(
            invalidate_on_filter_delete,
            sender=AbuseFilter,
            dispatch_uid="abuse.filter.invalidate.delete",
        )
