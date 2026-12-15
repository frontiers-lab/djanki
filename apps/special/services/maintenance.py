"""Maintenance actions exposed by the special pages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from apps.core.services.gc import gc_unreferenced_content
from apps.core.services.links import rebuild_link_bindings
from apps.core.services.titles import rebuild_title_bindings
from apps.file.services.usage import rebuild_file_usage_bindings
from apps.interface.services.projection import rebuild_interface_messages
from apps.property.services.categories import rebuild_category_bindings
from apps.template.services.projections import rebuild_template_bindings


@dataclass(frozen=True)
class MaintenanceAction:
    """One permission-gated maintenance command."""

    slug: str
    label: str
    description: str
    event: str
    supports_check: bool
    requires_confirm: bool
    run: Callable[[bool], dict[str, Any]]


def _report(report: object) -> dict[str, Any]:
    """Return a dataclass report as a plain dictionary."""
    return dict(vars(report))


MAINTENANCE_ACTIONS: dict[str, MaintenanceAction] = {
    "rebuild-title-bindings": MaintenanceAction(
        slug="rebuild-title-bindings",
        label="Rebuild title bindings",
        description="Reconcile TitleBinding rows with every page's current properties.",
        event="maintenance.title_bindings",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: _report(rebuild_title_bindings(check_only=check_only)),
    ),
    "rebuild-category-bindings": MaintenanceAction(
        slug="rebuild-category-bindings",
        label="Rebuild category bindings",
        description="Reconcile CategoryBinding rows with current category properties.",
        event="maintenance.category_bindings",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: _report(rebuild_category_bindings(check_only=check_only)),
    ),
    "rebuild-link-bindings": MaintenanceAction(
        slug="rebuild-link-bindings",
        label="Rebuild link bindings",
        description="Reconcile link and external-link projections with page text.",
        event="maintenance.link_bindings",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: _report(rebuild_link_bindings(check_only=check_only)),
    ),
    "rebuild-file-usage": MaintenanceAction(
        slug="rebuild-file-usage",
        label="Rebuild file usage",
        description="Reconcile file-usage bindings with parsed file links.",
        event="maintenance.file_usage",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: _report(rebuild_file_usage_bindings(check_only=check_only)),
    ),
    "rebuild-interface-messages": MaintenanceAction(
        slug="rebuild-interface-messages",
        label="Rebuild interface messages",
        description=(
            "Reconcile interface-message overrides with MediaWiki-namespace pages; "
            "reports drift in check mode and replaced rows in run mode."
        ),
        event="maintenance.interface_messages",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: {"rows": rebuild_interface_messages(check_only=check_only)},
    ),
    "rebuild-template-bindings": MaintenanceAction(
        slug="rebuild-template-bindings",
        label="Rebuild template bindings",
        description="Reconcile transclusion bindings with current page text.",
        event="maintenance.template_bindings",
        supports_check=True,
        requires_confirm=False,
        run=lambda check_only: {"affected": rebuild_template_bindings(check_only=check_only)},
    ),
    "gc-content": MaintenanceAction(
        slug="gc-content",
        label="Garbage-collect content",
        description="Delete content rows that no revision slot references.",
        event="maintenance.gc_content",
        supports_check=True,
        requires_confirm=True,
        run=lambda check_only: _report(gc_unreferenced_content(check_only=check_only)),
    ),
}
"""All maintenance actions, keyed by route slug."""


def _search_index(check_only: bool) -> dict[str, Any]:
    """Rebuild or drift-check the database search projection."""
    from apps.search.services.index import rebuild_search_index

    return {"differences_or_prior_count": rebuild_search_index(check_only=check_only)}


def _push_search_index(check_only: bool) -> dict[str, Any]:
    """Reset and push the remote (Rust) search index when configured."""
    from apps.search.services.remote import get_client, rebuild_remote_search_index

    if get_client() is None:
        return {"configured": False, "pushed": 0}
    return {"configured": True, "pushed": rebuild_remote_search_index()}


def _purge_checkuser(check_only: bool) -> dict[str, Any]:
    """Count or delete CheckUser events past the retention window."""
    from datetime import timedelta

    from django.conf import settings
    from django.utils import timezone

    from apps.checkuser.models import CheckUserEvent

    days = int(getattr(settings, "DJANKI_CHECKUSER_RETENTION_DAYS", 90))
    cutoff = timezone.now() - timedelta(days=days)
    queryset = CheckUserEvent.objects.filter(timestamp__lt=cutoff)
    if check_only:
        return {"retention_days": days, "eligible": queryset.count()}
    deleted, _ = queryset.delete()
    return {"retention_days": days, "deleted": deleted}


def _notify_watchlist(check_only: bool) -> dict[str, Any]:
    """Send pending watchlist-change notification email."""
    from apps.user.services.watchlist_notifications import notify_watchlist_changes

    return dict(notify_watchlist_changes())


def _notify_protection_expiry(check_only: bool) -> dict[str, Any]:
    """Send protection-expiry notification email."""
    from apps.user.services.protection_notifications import notify_protection_expiry

    return dict(notify_protection_expiry())


def _sync_user_rights(check_only: bool) -> dict[str, Any]:
    """Expire group grants and resync group membership."""
    from apps.user.services.rights import expire_group_grants

    return {"users_synchronized": expire_group_grants()}


def _prune_sessions(check_only: bool) -> dict[str, Any]:
    """Count or delete session projection rows older than 30 days."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.user.models import UserSession
    from apps.user.services.sessions import prune_sessions

    cutoff = timezone.now() - timedelta(days=30)
    if check_only:
        from django.db.models import Q

        eligible = UserSession.objects.filter(
            Q(expires_at__lt=cutoff) | Q(revoked_at__lt=cutoff)
        ).count()
        return {"retention_days": 30, "eligible": eligible}
    return {"retention_days": 30, "deleted": prune_sessions(cutoff)}


MAINTENANCE_ACTIONS.update(
    {
        "rebuild-search-index": MaintenanceAction(
            slug="rebuild-search-index",
            label="Rebuild search index",
            description="Reconcile database search documents with current revisions.",
            event="maintenance.search_index",
            supports_check=True,
            requires_confirm=False,
            run=_search_index,
        ),
        "push-search-index": MaintenanceAction(
            slug="push-search-index",
            label="Push search index",
            description=(
                "Reset the remote Rust search index and push every visible "
                "current page. Reports configured=false when no search "
                "service URL is set."
            ),
            event="maintenance.search_index_push",
            supports_check=False,
            requires_confirm=True,
            run=_push_search_index,
        ),
        "purge-checkuser": MaintenanceAction(
            slug="purge-checkuser",
            label="Purge CheckUser events",
            description="Delete CheckUser events older than the retention window.",
            event="maintenance.purge_checkuser",
            supports_check=True,
            requires_confirm=True,
            run=_purge_checkuser,
        ),
        "notify-watchlist": MaintenanceAction(
            slug="notify-watchlist",
            label="Send watchlist notifications",
            description="Email opted-in watchers about new revisions.",
            event="maintenance.notify_watchlist",
            supports_check=False,
            requires_confirm=True,
            run=_notify_watchlist,
        ),
        "notify-protection-expiry": MaintenanceAction(
            slug="notify-protection-expiry",
            label="Send protection-expiry notifications",
            description="Email protectors and watchers about expiring protections.",
            event="maintenance.notify_protection_expiry",
            supports_check=False,
            requires_confirm=True,
            run=_notify_protection_expiry,
        ),
        "sync-user-rights": MaintenanceAction(
            slug="sync-user-rights",
            label="Sync user rights",
            description="Remove expired group grants and resync group membership.",
            event="maintenance.sync_user_rights",
            supports_check=False,
            requires_confirm=False,
            run=_sync_user_rights,
        ),
        "prune-sessions": MaintenanceAction(
            slug="prune-sessions",
            label="Prune sessions",
            description="Delete session rows expired or revoked more than 30 days ago.",
            event="maintenance.prune_sessions",
            supports_check=True,
            requires_confirm=True,
            run=_prune_sessions,
        ),
    }
)


def queue_status() -> dict[str, Any]:
    """Return Job/Outbox counts and the most recent problem rows.

    Shown on the maintenance page to operators (``core.run_maintenance``) so a
    stuck queue is visible without shell or admin access. Payloads are
    never included; only type, state, attempts and the last error.
    """
    from django.db.models import Count

    from apps.core.models.job import Job
    from apps.core.models.outbox import OutboxEvent

    job_counts = {
        row["status"]: row["total"]
        for row in Job.objects.values("status").annotate(total=Count("id"))
    }
    outbox_pending = OutboxEvent.objects.filter(delivered_at__isnull=True)
    return {
        "job_counts": job_counts,
        "jobs_total": sum(job_counts.values()),
        "recent_jobs": list(Job.objects.exclude(status="done").order_by("-updated_at", "-id")[:10]),
        "outbox_pending": outbox_pending.count(),
        "outbox_delivered": OutboxEvent.objects.filter(delivered_at__isnull=False).count(),
        "recent_outbox": list(outbox_pending.order_by("id")[:10]),
    }
