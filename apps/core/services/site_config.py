"""Site-configuration updates behind the native governance UI (issue #27).

The singleton :class:`~apps.core.models.site.SiteConfig` row is the runtime
source of truth for the site name, anonymous-read and registration switches,
email enablement, autoconfirm thresholds and the three blacklists. Saving
through this service takes effect on the next request: readers always fetch
the row (or the blacklist fields) fresh, and no process restart or cache
flush is involved. Environment blacklist settings remain an additional,
operator-owned layer unioned in by
:mod:`apps.core.services.blacklists`.
"""

from __future__ import annotations

from django.db import transaction

from apps.core.exceptions import ContentValidationError
from apps.core.hooks import dispatch_hook
from apps.core.models.site import SiteConfig
from apps.core.permissions import require
from apps.core.services.blacklists import invalid_blacklist_lines

EDITABLE_FIELDS = (
    "site_name",
    "anonymous_read",
    "open_registration",
    "email_enabled",
    "autoconfirm_age_days",
    "autoconfirm_edit_count",
    "title_blacklist",
    "username_blacklist",
    "spam_blacklist",
)
"""SiteConfig fields the governance form may change."""

BLACKLIST_FIELDS = ("title_blacklist", "username_blacklist", "spam_blacklist")
"""The three DB-backed blacklist fields, one regex per line."""


def update_site_config(*, actor, values: dict[str, object]) -> SiteConfig:
    """Validate and persist site-configuration ``values`` for ``actor``.

    Requires ``core.manage_site_config``. Unknown keys are rejected rather
    than silently ignored, blacklist lines must compile as regular
    expressions, and the change is recorded in the operation log with the
    names (never the values) of the fields that actually changed.

    Raises:
        PermissionDenied: If the actor lacks ``core.manage_site_config``.
        ContentValidationError: For unknown fields, a blank site name,
            negative thresholds or uncompilable blacklist patterns.
    """
    require(actor, "manage_site_config")
    unknown = sorted(set(values) - set(EDITABLE_FIELDS))
    if unknown:
        raise ContentValidationError(f"Unknown site configuration fields: {', '.join(unknown)}")
    cleaned: dict[str, object] = {}
    for field in EDITABLE_FIELDS:
        if field not in values:
            continue
        value = values[field]
        if field == "site_name":
            value = str(value).strip()
            if not value:
                raise ContentValidationError("The site name must not be empty")
            if len(value) > 255:
                raise ContentValidationError("The site name is too long")
        elif field in ("autoconfirm_age_days", "autoconfirm_edit_count"):
            try:
                value = int(str(value))
            except (TypeError, ValueError) as exc:
                raise ContentValidationError(f"{field} must be a whole number") from exc
            if value < 0:
                raise ContentValidationError(f"{field} must not be negative")
        elif field in BLACKLIST_FIELDS:
            value = str(value or "")
            invalid = invalid_blacklist_lines(value)
            if invalid:
                raise ContentValidationError(
                    f"Invalid regular expression in {field}: {invalid[0]}",
                    details={"field": field, "patterns": invalid},
                )
        else:
            value = bool(value)
        cleaned[field] = value
    with transaction.atomic():
        config = SiteConfig.objects.select_for_update().get_or_create(pk=1)[0]
        changed = [field for field, value in cleaned.items() if getattr(config, field) != value]
        for field in changed:
            setattr(config, field, cleaned[field])
        if changed:
            config.save(update_fields=[*changed, "updated_at"])
            dispatch_hook(
                "operation",
                event="site.config_updated",
                target_type="site",
                target_id=config.pk,
                actor=actor,
                target_title=config.site_name,
                details={"changed_fields": changed},
            )
    return config
