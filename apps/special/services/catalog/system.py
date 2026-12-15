"""System information for the bespoke special pages."""

from __future__ import annotations

import importlib.metadata
import platform
from typing import Any

import django
from django.utils import timezone

from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.file.models import File
from apps.user.models import Block, WikiUser


def statistics_context() -> dict[str, Any]:
    """Return site-wide counts, including rows hidden from the caller."""
    now = timezone.now()
    return {
        "pages": Page.objects.filter(is_deleted=False).count(),
        "revisions": Revision.objects.count(),
        "files": File.objects.filter(is_deleted=False).count(),
        "users": WikiUser.objects.filter(is_deleted=False).count(),
        "active_blocks": Block.active().count(),
        "generated_at": now,
    }


def version_context(user=None) -> dict[str, Any]:
    """Return runtime versions, backend status and plugin state.

    Backend kinds and configured/not-configured flags are public; no
    connection strings, hosts or credentials leave this function. Plugin
    and hook diagnostics (sources, errors, implementation counts) are only
    included for callers holding ``core.manage_site_config``.
    """
    from django.conf import settings
    from django.db import connection

    try:
        app_version = importlib.metadata.version("djanki")
    except importlib.metadata.PackageNotFoundError:
        app_version = "unknown"
    try:
        database_ok = connection.is_usable()
    except Exception:  # noqa: BLE001 - status page must not fail on DB errors
        database_ok = False
    cache_backend = settings.CACHES.get("default", {}).get("BACKEND", "")
    plugins: list[dict[str, Any]] = []
    try:
        from apps.extension.plugins import registered_plugins

        plugins = [
            {
                "name": entry.name,
                "version": entry.version,
                "description": entry.plugin.description,
                "enabled": entry.enabled,
                "source": entry.source,
            }
            for entry in registered_plugins()
        ]
    except Exception:  # noqa: BLE001 - plugin listing is best-effort
        plugins = []
    context: dict[str, Any] = {
        "app": app_version,
        "django": django.get_version(),
        "python": platform.python_version(),
        "database": connection.vendor,
        "database_ok": database_ok,
        "cache": cache_backend.rsplit(".", 1)[-1] if cache_backend else "—",
        "parser_service": bool(getattr(settings, "DJANKI_PARSER_SERVICE_URL", "")),
        "search_service": bool(getattr(settings, "DJANKI_SEARCH_SERVICE_URL", "")),
        "plugins": plugins,
        "hook_specs": None,
        "hook_problems": None,
    }
    from apps.core.permissions import can

    if user is not None and can(user, "manage_site_config"):
        from apps.extension.plugins import registered_plugins
        from common.hooks import hook_registry

        context["plugins"] = [
            {
                "name": entry.name,
                "version": entry.version,
                "description": entry.plugin.description,
                "source": entry.source,
                "enabled": entry.enabled,
                "setup": entry.setup,
                "error": entry.error or "",
                "implementations": len(entry.implementations),
                "requires": ", ".join(entry.plugin.requires),
            }
            for entry in registered_plugins()
        ]
        context["hook_specs"] = [
            {
                "name": name,
                "kind": hook_registry.get_spec(name).kind.value,
                "implementations": len(hook_registry.implementations(name)),
            }
            for name in hook_registry.spec_names()
        ]
        context["hook_problems"] = [
            f"{diagnostic.spec} [{diagnostic.code}]: {diagnostic.message}"
            for diagnostic in hook_registry.validate()
        ]
    return context
