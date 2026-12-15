"""User, group and operation-log listings."""

from __future__ import annotations

from datetime import timedelta

from django.contrib.auth.models import Group
from django.db.models import Count, Max
from django.urls import reverse
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.permissions import can_review_suppressed
from apps.core.selectors import active_primary_bindings_prefetch, visible_pages
from apps.special.services.cells import (
    datetime_cell,
    number_cell,
    page_cell,
    revision_cell,
    text_cell,
    url_cell,
)
from apps.special.services.listings import Column, Listing, Param
from apps.special.services.catalog.logs import details_text
from apps.special.services.operations import EVENT_LOG_TYPES, visible_operation_history
from apps.user.models import WikiUser


def _days(params: dict[str, str]) -> int:
    """Return a bounded day window for active users."""
    try:
        return max(1, min(int(params.get("days", "30") or "30"), 3650))
    except ValueError:
        return 30


def _active_users(request, params):
    """Return edit counts for visible, non-suppressed revisions in the window."""
    queryset = Revision.objects.filter(
        author__isnull=False,
        deleted=False,
        created_at__gte=timezone.now() - timedelta(days=_days(params)),
        page_id__in=visible_pages(request.user).values("pk"),
    )
    if not can_review_suppressed(request.user):
        queryset = queryset.filter(suppressed=False)
    return (
        queryset.values("author", "author_name")
        .annotate(edits=Count("id"), last=Max("created_at"))
        .order_by("-edits", "author_name")
    )


ACTIVE_USERS = Listing(
    slug="active-users",
    title="Active users",
    description="Users with revisions inside the requested window.",
    section="users",
    columns=(
        Column("user", "User", "text"),
        Column("edits", "Edits", "number"),
        Column("last", "Last edit", "datetime"),
    ),
    source=lambda request, params: _active_users(request, params),
    row=lambda row, user: [
        url_cell(
            row["author_name"],
            reverse("wiki-contributions", kwargs={"username": row["author_name"]}),
        ),
        number_cell(row["edits"]),
        datetime_cell(row["last"]),
    ],
    params=(Param("days", "Days", max_length=4),),
)


def _contributions(request, params):
    """Return visible, non-suppressed revisions by the requested user."""
    username = params.get("user", "")
    if not username:
        return Revision.objects.none()
    queryset = Revision.objects.filter(
        author__username=username,
        deleted=False,
        page_id__in=visible_pages(request.user).values("pk"),
    )
    if not can_review_suppressed(request.user):
        queryset = queryset.filter(suppressed=False)
    return (
        queryset.select_related("page")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("-created_at", "-pk")
    )


USER_CONTRIBUTIONS = Listing(
    slug="user-contributions",
    title="User contributions",
    description="Revisions by one user, newest first.",
    section="users",
    columns=(
        Column("revision", "Revision", "revision"),
        Column("page", "Page", "page"),
        Column("comment", "Comment", "text"),
        Column("when", "When", "datetime"),
    ),
    source=lambda request, params: _contributions(request, params),
    row=lambda revision, user: [
        revision_cell(revision.pk),
        page_cell(revision.page),
        text_cell(revision.comment or "—"),
        datetime_cell(revision.created_at),
    ],
    params=(Param("user", "User"),),
)


def _users(request, params):
    """Return accounts filtered by username prefix and group."""
    queryset = WikiUser.objects.filter(is_deleted=False).prefetch_related("groups")
    prefix = params.get("prefix", "")
    if prefix:
        queryset = queryset.filter(username__istartswith=prefix)
    group = params.get("group", "")
    if group:
        queryset = queryset.filter(groups__name=group)
    return queryset.distinct().order_by("username")


USERS = Listing(
    slug="users",
    title="Users",
    description="Accounts and their groups.",
    section="users",
    columns=(
        Column("user", "User", "text"),
        Column("groups", "Groups", "text"),
        Column("active", "Active", "text"),
    ),
    source=_users,
    row=lambda member, user: [
        url_cell(
            member.username,
            reverse("wiki-contributions", kwargs={"username": member.username}),
        ),
        text_cell(", ".join(group.name for group in member.groups.all()) or "—"),
        text_cell("yes" if member.is_active else "no"),
    ],
    params=(Param("prefix", "Username prefix"), Param("group", "Group")),
)

GROUPS = Listing(
    slug="groups",
    title="Groups",
    description="Groups and their permission counts.",
    section="users",
    columns=(Column("group", "Group", "text"), Column("permissions", "Permissions", "number")),
    source=lambda request, params: Group.objects.annotate(
        permission_count=Count("permissions")
    ).order_by("name"),
    row=lambda group, user: [text_cell(group.name), number_cell(group.permission_count)],
)


def _event_cell(entry):
    """Return the event cell, linked to its dedicated log page when one exists."""
    log_type = EVENT_LOG_TYPES.get(entry.event)
    if log_type:
        return url_cell(entry.event, reverse("wiki-special-log", kwargs={"log_type": log_type}))
    return text_cell(entry.event)


def _log_source(request, params):
    """Return unified log rows with target, performer and day filters."""
    from django.db.models import Q

    queryset = visible_operation_history(
        request.user,
        target_type=params.get("target_type") or None,
        event=params.get("event") or None,
    )
    target = (params.get("target") or "").strip()
    if target:
        queryset = queryset.filter(target_title__icontains=target)
    performer = (params.get("performer") or "").strip()
    if performer:
        queryset = queryset.filter(
            Q(actor_name__icontains=performer) | Q(actor__username__icontains=performer)
        )
    days = (params.get("days") or "").strip()
    if days.isdigit():
        queryset = queryset.filter(
            created_at__gte=timezone.now() - timedelta(days=max(1, min(int(days), 3650)))
        )
    return queryset


LOG = Listing(
    slug="log",
    title="Operation log",
    description="Unified operation history, newest first.",
    section="users",
    columns=(
        Column("event", "Event", "text"),
        Column("target", "Target", "text"),
        Column("actor", "Actor", "text"),
        Column("reason", "Reason", "text"),
        Column("details", "Details", "text"),
        Column("when", "When", "datetime"),
    ),
    source=lambda request, params: _log_source(request, params),
    row=lambda entry, user: [
        _event_cell(entry),
        text_cell(entry.target_title or f"{entry.target_type} {entry.target_id or ''}".strip()),
        text_cell(entry.actor_name or "—"),
        text_cell(entry.reason or "—"),
        text_cell(details_text(entry)),
        datetime_cell(entry.created_at),
    ],
    params=(
        Param("target_type", "Target type"),
        Param("event", "Event"),
        Param("target", "Target title"),
        Param("performer", "Performer", max_length=150),
        Param("days", "Days", max_length=4),
    ),
)


def _group_members(request, params, group_name: str):
    """Return live accounts that belong to the named group."""
    return (
        WikiUser.objects.filter(is_deleted=False, groups__name=group_name)
        .prefetch_related("groups")
        .distinct()
        .order_by("username")
    )


def _group_member_row(member, user) -> list[dict[str, str]]:
    """Return the user, group and join-date cells for one group member."""
    return [
        url_cell(
            member.username,
            reverse("wiki-contributions", kwargs={"username": member.username}),
        ),
        text_cell(", ".join(group.name for group in member.groups.all()) or "—"),
        datetime_cell(member.date_joined),
    ]


LIST_ADMINS = Listing(
    slug="list-admins",
    title="Administrators",
    description="Accounts in the sysop group.",
    section="users",
    columns=(
        Column("user", "User", "text"),
        Column("groups", "Groups", "text"),
        Column("joined", "Joined", "datetime"),
    ),
    source=lambda request, params: _group_members(request, params, "sysop"),
    row=_group_member_row,
    empty_message="No administrators.",
)

LIST_BOTS = Listing(
    slug="list-bots",
    title="Bots",
    description="Accounts in the bot group.",
    section="users",
    columns=(
        Column("user", "User", "text"),
        Column("groups", "Groups", "text"),
        Column("joined", "Joined", "datetime"),
    ),
    source=lambda request, params: _group_members(request, params, "bot"),
    row=_group_member_row,
    empty_message="No bots.",
)


CATALOG: dict[str, Listing] = {
    listing.slug: listing
    for listing in (ACTIVE_USERS, USER_CONTRIBUTIONS, USERS, GROUPS, LOG, LIST_ADMINS, LIST_BOTS)
}
"""Listings owned by this module, keyed by route slug."""
