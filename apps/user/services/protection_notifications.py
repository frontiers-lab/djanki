"""Notify protectors and watchers when a page protection expires.

The sweep is intentionally command-line driven (cron style) rather than attached to
request traffic. It scans protection rows with an expiry, classifies each into the
``soon`` or ``expired`` window, and sends one message per eligible recipient. A
:class:`~apps.user.models.ProtectionExpiryNotice` row records every successful send,
so repeated runs are idempotent.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.core.constants import ProtectionLevel
from apps.core.models.protection import PageProtection
from apps.core.namespaces import namespace_name
from apps.core.selectors import active_primary_bindings_prefetch
from apps.user.models import (
    ProtectionExpiryKind,
    ProtectionExpiryNotice,
    UserPreferences,
    Watch,
    WikiUser,
)
from apps.user.services.email import email_available, send_protection_expiry_email
from apps.user.services.watchlist import unexpired_watch_q

logger = logging.getLogger(__name__)

DEFAULT_WARNING_DAYS = 7
"""Fallback warning window when the setting is missing or invalid."""


def configured_warning_days() -> int:
    """Return the configured number of days before expiry to send a warning."""
    raw = getattr(settings, "DJANKI_PROTECTION_EXPIRY_WARNING_DAYS", DEFAULT_WARNING_DAYS)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_WARNING_DAYS


def _site_url(path: str) -> str:
    """Prefix ``path`` with ``DJANKI_SITE_URL`` when one is configured."""
    base = str(getattr(settings, "DJANKI_SITE_URL", "") or "").rstrip("/")
    return f"{base}{path}" if base else path


def _page_url(protection: PageProtection) -> str:
    """Return an absolute-ish URL for the protected page, or its page-info fallback."""
    page = protection.page
    title = page.primary_title
    if not title:
        return _site_url(reverse("wiki-special-page-info"))
    name = namespace_name(page.namespace)
    full = f"{name}:{title.replace(' ', '_')}" if name else title.replace(" ", "_")
    return _site_url(reverse("wiki-page", kwargs={"title": full}))


def log_url() -> str:
    """Return the protection-log listing URL."""
    return _site_url(reverse("wiki-special-listing", kwargs={"listing": "protection-log"}))


def _candidate_users(protection: PageProtection) -> list[WikiUser]:
    """Return the protector and every watcher of the protected page."""
    user_ids = set(
        Watch.objects.filter(page_id=protection.page_id)
        .filter(unexpired_watch_q())
        .values_list("user_id", flat=True)
    )
    if protection.set_by_id is not None:
        user_ids.add(protection.set_by_id)
    if not user_ids:
        return []
    return list(WikiUser.objects.filter(pk__in=user_ids).order_by("pk"))


def _email_opted_in(preferences: dict[int, bool], user: WikiUser) -> bool:
    """Return whether the user accepts wiki email (absence of a row means yes)."""
    return preferences.get(user.pk, True)


def _notice_kind(
    expires_at: datetime,
    now: datetime,
    days: int,
) -> str | None:
    """Classify an expiry as ``soon``, ``expired`` or outside the window."""
    if expires_at <= now:
        return ProtectionExpiryKind.EXPIRED.value
    if expires_at <= now + timedelta(days=days):
        return ProtectionExpiryKind.SOON.value
    return None


def _already_notified(
    protection: PageProtection,
    kind: str,
    user: WikiUser,
    expires_at: datetime,
) -> bool:
    """Return whether this exact notice has already been recorded."""
    return ProtectionExpiryNotice.objects.filter(
        protection=protection,
        kind=kind,
        expires_at=expires_at,
        user=user,
    ).exists()


def notify_protection_expiry(
    *,
    now: datetime | None = None,
    warning_days: int | None = None,
) -> dict[str, int]:
    """Send due protection-expiry notices and return sent/skipped/failed counts.

    ``skipped`` counts recipients who were not eligible (deleted, inactive,
    unconfirmed, opted out, or mail disabled) and recipients already notified for
    this exact expiry. ``failed`` counts delivery errors, which are logged and left
    unrecorded so a later run can retry them.
    """
    moment = now or timezone.now()
    days = warning_days if warning_days is not None else configured_warning_days()
    days = max(0, days)
    mail_enabled = email_available()
    counts = {"sent": 0, "skipped": 0, "failed": 0}
    protections = (
        PageProtection.objects.filter(expires_at__isnull=False)
        .exclude(level=ProtectionLevel.OPEN)
        .select_related("page", "page__current_revision", "set_by")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("pk")
    )
    for protection in protections:
        expires_at = protection.expires_at
        page = protection.page
        current = page.current_revision
        if (
            expires_at is None
            or page.is_deleted
            or page.is_suppressed
            or (current is not None and current.suppressed)
        ):
            continue
        kind = _notice_kind(expires_at, moment, days)
        if kind is None:
            continue
        candidates = _candidate_users(protection)
        preferences = dict(
            UserPreferences.objects.filter(
                user_id__in=[user.pk for user in candidates]
            ).values_list("user_id", "email_allow")
        )
        page_title = page.primary_title or f"Page {protection.page_id}"
        for user in candidates:
            eligible = (
                user.is_active
                and not user.is_deleted
                and bool(user.email)
                and user.email_confirmed_at is not None
                and _email_opted_in(preferences, user)
            )
            if not eligible or not mail_enabled:
                counts["skipped"] += 1
                continue
            if _already_notified(protection, kind, user, expires_at):
                counts["skipped"] += 1
                continue
            try:
                send_protection_expiry_email(
                    user=user,
                    page_title=page_title,
                    protection_action=protection.action,
                    kind=kind,
                    expires_at=expires_at,
                    page_url=_page_url(protection),
                    log_url=log_url(),
                )
            except Exception:  # noqa: BLE001 - one delivery failure must not stop the sweep
                logger.exception(
                    "Failed to send protection-expiry notice for protection %s to user %s",
                    protection.pk,
                    user.pk,
                )
                counts["failed"] += 1
                continue
            try:
                # A savepoint keeps the connection usable when the unique
                # constraint rejects a concurrent replay.
                with transaction.atomic():
                    ProtectionExpiryNotice.objects.create(
                        protection=protection,
                        user=user,
                        kind=kind,
                        expires_at=expires_at,
                    )
            except IntegrityError:
                # Another sweep recorded this exact notice between the dedupe check
                # and the insert. The email was a replay, not a fresh send.
                logger.debug("Protection-expiry notice already recorded for %s", user.pk)
                counts["skipped"] += 1
                continue
            counts["sent"] += 1
    return counts


__all__ = ["configured_warning_days", "log_url", "notify_protection_expiry"]
