"""Dedicated MediaWiki-style log pages built from the unified operation log."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from apps.core.models.page import Page
from apps.core.namespaces import FILE as FILE_NAMESPACE
from apps.core.namespaces import namespace_name
from apps.special.services.cells import (
    Cell,
    datetime_cell,
    page_url,
    text_cell,
    url_cell,
)
from apps.special.services.listings import Column, Listing, Param
from apps.special.services.operations import EVENT_LOG_TYPES, visible_log_history


@dataclass(frozen=True)
class LogType:
    """One dedicated log type and its display metadata."""

    key: str
    title: str
    description: str
    required_action: str | None = None


LOG_TYPE_ORDER: tuple[str, ...] = ("delete", "block", "rights", "upload", "move", "patrol")
"""Display order for the dedicated log tabs and index entries."""

LOG_TYPES: dict[str, LogType] = {
    "delete": LogType(
        "delete",
        "Deletion log",
        "Page deletions and restorations, newest first.",
    ),
    "block": LogType(
        "block",
        "Block log",
        "Blocks and unblocks, newest first.",
        required_action="block",
    ),
    "rights": LogType(
        "rights",
        "User rights log",
        "Group membership changes, newest first.",
    ),
    "upload": LogType(
        "upload",
        "Upload log",
        "Uploaded files, newest first.",
    ),
    "move": LogType(
        "move",
        "Move log",
        "Page and file renames, newest first.",
    ),
    "patrol": LogType(
        "patrol",
        "Patrol log",
        "Revision patrol changes, newest first.",
    ),
}
"""Metadata for each dedicated log type, keyed by the MediaWiki log name."""

ACTION_LABELS: dict[str, str] = {
    "page.deleted": "delete",
    "page.restored": "restore",
    "file.deleted": "delete",
    "file.restored": "restore",
    "user.blocked": "block",
    "user.unblocked": "unblock",
    "user.rights_changed": "rights",
    "file.uploaded": "upload",
    "page.moved": "move",
    "file.moved": "move",
    "page.patrolled": "patrol",
    "revision.suppressed": "suppress",
    "revision.unsuppressed": "unsuppress",
}
"""Human-readable action labels for the events that dedicated logs expose."""

MAX_DAYS = 3650
"""Upper bound for the ``days`` time-window filter."""


def _log_days(params: Mapping[str, str]) -> int | None:
    """Return a bounded day window, or ``None`` when the filter is blank."""
    raw = (params.get("days") or "").strip()
    if not raw:
        return None
    try:
        return max(1, min(int(raw), MAX_DAYS))
    except ValueError:
        return None


def _decorate_page_namespaces(request: HttpRequest, entries: Sequence[Any]) -> None:
    """Resolve the namespace of every page-target log row in one query."""
    page_ids = {
        entry.target_id
        for entry in entries
        if entry.target_type == "page" and entry.target_id is not None
    }
    if not page_ids:
        return
    namespaces = dict(Page.objects.filter(pk__in=page_ids).values_list("pk", "namespace"))
    for entry in entries:
        if entry.target_type == "page":
            setattr(entry, "_target_namespace", namespaces.get(entry.target_id, 0))


def _source(log_type: str) -> Callable[[HttpRequest, dict[str, str]], QuerySet[Any]]:
    """Build the filtered source callable for one dedicated log type."""

    def source(request: HttpRequest, params: dict[str, str]) -> QuerySet[Any]:
        """Return visible rows for ``log_type`` with target/performer/day filters."""
        days = _log_days(params)
        since = timezone.now() - timedelta(days=days) if days is not None else None
        queryset = visible_log_history(request.user, log_type=log_type, since=since)
        target = (params.get("target") or "").strip()
        if target:
            queryset = queryset.filter(target_title__icontains=target)
        performer = (params.get("performer") or "").strip()
        if performer:
            queryset = queryset.filter(
                Q(actor_name__icontains=performer) | Q(actor__username__icontains=performer)
            )
        return queryset

    return source


def _display_timestamp(value: object) -> str:
    """Format an ISO timestamp from operation details for display."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


def _string_list(value: object) -> list[str]:
    """Return a JSON list value as a list of strings."""
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return []


def _action_label(entry: Any) -> str:
    """Return the translated action label for one log row."""
    if entry.event == "page.patrolled":
        patrolled = (entry.details or {}).get("patrolled")
        return gettext("patrol" if patrolled else "unpatrol")
    return gettext(ACTION_LABELS.get(entry.event, entry.event))


def _action_cell(entry: Any) -> Cell:
    """Return the action cell, linked to the matching dedicated log page."""
    label = _action_label(entry)
    log_type = EVENT_LOG_TYPES.get(entry.event)
    if log_type:
        return url_cell(label, reverse("wiki-special-log", kwargs={"log_type": log_type}))
    return text_cell(label)


def _file_full_title(raw: str) -> str:
    """Return a file target with its ``File:`` prefix exactly once."""
    prefix = f"{namespace_name(FILE_NAMESPACE)}:"
    if raw.casefold().startswith(prefix.casefold()):
        return raw
    return f"{prefix}{raw}"


def _target_cell(entry: Any) -> Cell:
    """Return the target cell, linked when the target type is linkable."""
    raw = entry.target_title or f"{entry.target_type} {entry.target_id or ''}".strip()
    if entry.target_type == "user":
        return url_cell(raw, reverse("wiki-contributions", kwargs={"username": raw}))
    if entry.target_type == "page":
        namespace = getattr(entry, "_target_namespace", 0)
        return url_cell(raw, page_url(namespace, raw))
    if entry.target_type == "file":
        title = _file_full_title(raw).replace(" ", "_")
        return url_cell(raw, reverse("wiki-page", kwargs={"title": title}))
    if entry.target_type == "revision" and entry.target_id:
        return url_cell(raw, reverse("wiki-revision", kwargs={"lookup": entry.target_id}))
    return text_cell(raw)


def _performer_cell(entry: Any) -> Cell:
    """Return the performer cell, linked to contributions for an account."""
    name = entry.actor_name or "—"
    if entry.actor_id:
        return url_cell(name, reverse("wiki-contributions", kwargs={"username": name}))
    return text_cell(name)


def details_text(entry: Any) -> str:
    """Return the event-specific detail summary for one log row.

    ``entry`` only needs ``event``, ``details`` and ``target_id`` attributes, so
    the recent-changes row model can reuse the same formatting as the dedicated
    log pages.
    """
    details = entry.details or {}
    event = entry.event
    if event in {"revision.suppressed", "revision.unsuppressed"}:
        return f"{gettext('revision')} {entry.target_id}" if entry.target_id else "—"
    if event in {"page.deleted", "page.restored", "file.deleted", "file.restored"}:
        revision_id = details.get("revision_id")
        return f"{gettext('revision')} {revision_id}" if revision_id else "—"
    if event == "user.blocked":
        expires_at = details.get("expires_at")
        parts = [
            (
                f"{gettext('expires')} {_display_timestamp(expires_at)}"
                if expires_at
                else gettext("indefinite")
            )
        ]
        for key, label in (
            ("autoblock", "autoblock"),
            ("soft", "soft"),
            ("no_create", "no-create"),
        ):
            if details.get(key):
                parts.append(gettext(label))
        return ", ".join(parts)
    if event == "user.unblocked":
        lifted = details.get("blocks_lifted", 1)
        return f"{lifted} {gettext('blocks lifted')}"
    if event == "user.rights_changed":
        parts = []
        added = _string_list(details.get("added"))
        removed = _string_list(details.get("removed"))
        if added:
            parts.append(f"+ {', '.join(added)}")
        if removed:
            parts.append(f"− {', '.join(removed)}")
        expires_at = details.get("expires_at")
        if expires_at:
            parts.append(f"{gettext('expires')} {_display_timestamp(expires_at)}")
        return "; ".join(parts) or "—"
    if event == "file.uploaded":
        parts = []
        size = details.get("size")
        if size is not None:
            parts.append(f"{size} {gettext('bytes')}")
        revision_number = details.get("revision_number")
        if revision_number is not None:
            parts.append(f"{gettext('revision')} {revision_number}")
        return ", ".join(parts) or "—"
    if event in {"page.moved", "file.moved"}:
        old_title = details.get("old_title")
        new_title = details.get("new_title")
        if old_title and new_title:
            return f"{old_title} → {new_title}"
        return "—"
    if event == "page.patrolled":
        revision_id = details.get("revision_id") or entry.target_id
        state = gettext("patrolled") if details.get("patrolled") else gettext("unpatrolled")
        if revision_id:
            return f"{state}, {gettext('revision')} {revision_id}"
        return state
    return "—"


def _row(entry: Any, user: Any) -> list[Cell]:
    """Return one formatted row for a dedicated log table."""
    return [
        datetime_cell(entry.created_at),
        _action_cell(entry),
        _target_cell(entry),
        _performer_cell(entry),
        text_cell(entry.reason or "—"),
        text_cell(details_text(entry)),
    ]


def _build(log_type: str) -> Listing:
    """Build the declarative listing for one dedicated log type."""
    meta = LOG_TYPES[log_type]
    return Listing(
        slug=f"log-{log_type}",
        title=meta.title,
        description=meta.description,
        section="system",
        columns=(
            Column("timestamp", "Timestamp", "datetime"),
            Column("action", "Action", "text"),
            Column("target", "Target", "text"),
            Column("performer", "Performer", "text"),
            Column("reason", "Reason", "text"),
            Column("details", "Details", "text"),
        ),
        source=_source(log_type),
        row=_row,
        params=(
            Param("target", "Target title"),
            Param("performer", "Performer", max_length=150),
            Param("days", "Days", max_length=4),
        ),
        empty_message="No log entries match these filters.",
        required_action=meta.required_action,
        decorate=_decorate_page_namespaces,
    )


LOG_LISTINGS: dict[str, Listing] = {log_type: _build(log_type) for log_type in LOG_TYPE_ORDER}
"""Dedicated log listings keyed by the MediaWiki log type (not route slugs)."""


def get_log_listing(log_type: str) -> Listing | None:
    """Return the dedicated log listing for ``log_type``, if it exists."""
    return LOG_LISTINGS.get(log_type)


def log_nav_entries() -> list[dict[str, object]]:
    """Return translated index/tab entries for the unified and dedicated logs."""
    entries: list[dict[str, object]] = [
        {
            "log_type": None,
            "label": gettext("All logs"),
            "description": gettext("Every recorded operation, newest first."),
            "url": reverse("wiki-special-listing", kwargs={"listing": "log"}),
        }
    ]
    for log_type in LOG_TYPE_ORDER:
        meta = LOG_TYPES[log_type]
        entries.append(
            {
                "log_type": log_type,
                "label": gettext(meta.title),
                "description": gettext(meta.description),
                "url": reverse("wiki-special-log", kwargs={"log_type": log_type}),
            }
        )
    return entries


def log_tab_links(active: str | None) -> list[dict[str, object]]:
    """Return log navigation entries marked as active for the current page."""
    return [{**entry, "active": entry["log_type"] == active} for entry in log_nav_entries()]
