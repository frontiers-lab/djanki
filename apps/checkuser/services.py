"""CheckUser recording and lookup services (ADR 0063).

Recording is deliberately fail-open: a broken audit table must never abort an
edit, a login or a block. Lookups are read-only, aggregate at most
:data:`MAX_AGGREGATE_ROWS` values, and omit hidden rows entirely for callers that
are not superusers.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from django.db import models as django_models
from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from apps.checkuser.context import build_request_context, current_request_context
from apps.checkuser.models import CheckUserEvent
from apps.user.models import WikiUser
from common.utils import actor_name

logger = logging.getLogger(__name__)

EVENT_LOGIN = "auth.login"
"""Event name for a successful session sign-in."""

RECORDED_OPERATION_EVENTS = frozenset(
    {
        "page.created",
        "page.edited",
        "page.deleted",
        "page.protected",
        "page.moved",
        "user.blocked",
        "user.unblocked",
        "user.rights_changed",
    }
)
"""Operation-hook events that CheckUser stores, mirroring the required boundaries."""

MAX_LOOKUP_EVENTS = 200
"""Event rows returned by one lookup; older matches are counted but not listed."""

MAX_AGGREGATE_ROWS = 25
"""IPs, user agents or account names shown in one aggregate table."""

_EVENT_MAX_LENGTH = 64
_USERNAME_MAX_LENGTH = 150
_TARGET_TYPE_MAX_LENGTH = 32
_TARGET_TITLE_MAX_LENGTH = 255
_REQUEST_ID_MAX_LENGTH = 64
_USER_AGENT_MAX_LENGTH = 512


@dataclass(frozen=True)
class Aggregate:
    """One counted value from an IP, user-agent or account grouping."""

    value: str
    count: int


@dataclass(frozen=True)
class LookupResult:
    """Bounded CheckUser lookup output for one subject."""

    mode: str
    subject: str
    events: list[CheckUserEvent] = field(default_factory=list)
    ips: list[Aggregate] = field(default_factory=list)
    user_agents: list[Aggregate] = field(default_factory=list)
    accounts: list[Aggregate] = field(default_factory=list)
    total_events: int = 0
    truncated: bool = False


def record_event(
    *,
    event: str,
    actor: WikiUser | None = None,
    username: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
    target_type: str = "",
    target_id: int | None = None,
    target_title: str = "",
    request_id: str = "",
    extra: dict[str, object] | None = None,
    hidden: bool = False,
) -> CheckUserEvent | None:
    """Append one CheckUser row, returning ``None`` when the write fails.

    The savepoint keeps a failed audit insert from poisoning the surrounding
    domain transaction. Values are truncated to the model limits because
    PostgreSQL rejects overlong strings instead of silently clipping them.
    """
    row = CheckUserEvent(
        timestamp=timezone.now(),
        event=event[:_EVENT_MAX_LENGTH],
        actor=actor,
        username=(username or actor_name(actor))[:_USERNAME_MAX_LENGTH],
        ip_address=ip_address or None,
        user_agent=user_agent[:_USER_AGENT_MAX_LENGTH],
        target_type=target_type[:_TARGET_TYPE_MAX_LENGTH],
        target_id=target_id,
        target_title=target_title[:_TARGET_TITLE_MAX_LENGTH],
        request_id=request_id[:_REQUEST_ID_MAX_LENGTH],
        extra=extra or {},
        hidden=hidden,
    )
    try:
        with transaction.atomic():
            row.save()
    except Exception:  # noqa: BLE001 - auditing must never break the request path
        logger.exception("Failed to record CheckUser event %s", event)
        return None
    return row


def _wiki_user(actor: object | None) -> WikiUser | None:
    """Return *actor* when it is a persisted user, otherwise ``None``."""
    return actor if isinstance(actor, WikiUser) else None


def record_operation_event(
    *,
    event: str,
    target_type: str,
    target_id: int | None,
    actor: object,
    target_title: str = "",
    reason: str = "",
    details: dict[str, object] | None = None,
) -> None:
    """Record one ``operation`` hook event; unknown events and failures are ignored.

    This is the hook listener registered by :class:`apps.checkuser.apps.CheckUserConfig`.
    It never raises, so a CheckUser problem cannot roll back the page, block or
    rights change that emitted the event.
    """
    try:
        if event not in RECORDED_OPERATION_EVENTS:
            return
        request_context = current_request_context()
        extra: dict[str, object] = {}
        if reason:
            extra["reason"] = reason
        if details:
            extra["details"] = details
        record_event(
            event=event,
            actor=_wiki_user(actor),
            username=actor_name(actor),
            ip_address=request_context.ip_address if request_context else None,
            user_agent=request_context.user_agent if request_context else "",
            target_type=target_type,
            target_id=target_id,
            target_title=target_title,
            request_id=request_context.request_id if request_context else "",
            extra=extra,
        )
    except Exception:  # noqa: BLE001 - the operation hook propagates by default
        logger.exception("Failed to record CheckUser operation event %s", event)


def record_login(request: HttpRequest, user: WikiUser) -> CheckUserEvent | None:
    """Record one successful sign-in with the request's IP and user agent.

    The middleware normally supplies the attribution; ``build_request_context``
    is a fallback for callers (tests, management code) that invoke the login
    signal without the middleware in the chain.
    """
    context = current_request_context()
    if context is None:
        context = build_request_context(request)
    return record_event(
        event=EVENT_LOGIN,
        actor=user,
        username=user.get_username(),
        ip_address=context.ip_address,
        user_agent=context.user_agent,
        request_id=context.request_id,
        extra={"auth": "session"},
    )


def set_hidden(event_id: int, *, hidden: bool = True) -> int:
    """Mark one event hidden (or visible) without changing any append-only field.

    Returns:
        The number of updated rows (``0`` or ``1``).
    """
    return CheckUserEvent.objects.filter(pk=event_id).update(hidden=hidden)


def _visible_events(viewer: object | None) -> QuerySet[CheckUserEvent]:
    """Return the rows *viewer* may see; hidden rows are superuser-only."""
    queryset = CheckUserEvent.objects.all()
    if not getattr(viewer, "is_superuser", False):
        queryset = queryset.filter(hidden=False)
    return queryset


def _load_events(
    queryset: QuerySet[CheckUserEvent], max_events: int
) -> tuple[list[CheckUserEvent], int, bool]:
    """Return ``(rows, total, truncated)`` for one bounded event query."""
    ordered = queryset.order_by("-timestamp", "-pk")
    total = ordered.count()
    rows = list(ordered[: max_events + 1])
    truncated = len(rows) > max_events
    return rows[:max_events], total, truncated


def _aggregate(
    queryset: QuerySet[CheckUserEvent], field_name: str, max_rows: int
) -> list[Aggregate]:
    """Group *queryset* by a non-empty field and return at most *max_rows* counts.

    A ``GenericIPAddressField`` prepares ``""`` as ``NULL``, so excluding the empty
    string would compile to a comparison against ``NULL`` and drop every row. The
    empty-value filter is therefore applied only to character fields.
    """
    field = CheckUserEvent._meta.get_field(field_name)
    filtered = queryset.exclude(**{f"{field_name}__isnull": True})
    if not isinstance(field, django_models.GenericIPAddressField):
        filtered = filtered.exclude(**{f"{field_name}": ""})
    grouped = (
        filtered.values(field_name)
        .annotate(count=Count("pk"))
        .order_by("-count", field_name)[:max_rows]
    )
    results: list[Aggregate] = []
    for row in grouped:
        value = row[field_name]
        if value:
            results.append(Aggregate(value=str(value), count=int(row["count"])))
    return results


def lookup_user(
    user: WikiUser,
    *,
    viewer: object | None = None,
    max_events: int = MAX_LOOKUP_EVENTS,
    max_aggregates: int = MAX_AGGREGATE_ROWS,
) -> LookupResult:
    """Look up events attributed to *user* and accounts sharing their IP or agent.

    ``viewer`` decides hidden-row visibility: only a superuser sees hidden rows,
    and hidden rows never influence the IP, user-agent or related-account
    aggregates for anyone else. Related accounts are derived from the subject's
    top IPs and user agents, so the fan-out stays bounded.
    """
    base = _visible_events(viewer)
    username = user.get_username()
    subject = base.filter(Q(actor=user) | Q(username=username))
    events, total, truncated = _load_events(subject, max_events)
    ips = _aggregate(subject, "ip_address", max_aggregates)
    user_agents = _aggregate(subject, "user_agent", max_aggregates)

    condition = Q()
    if ips:
        condition |= Q(ip_address__in=[item.value for item in ips])
    if user_agents:
        condition |= Q(user_agent__in=[item.value for item in user_agents])
    related = base.exclude(Q(actor=user) | Q(username=username))
    related = related.filter(condition).exclude(username="") if condition else related.none()
    accounts = _aggregate(related, "username", max_aggregates)

    return LookupResult(
        mode="user",
        subject=username,
        events=events,
        ips=ips,
        user_agents=user_agents,
        accounts=accounts,
        total_events=total,
        truncated=truncated,
    )


def lookup_ip(
    ip: str,
    *,
    viewer: object | None = None,
    max_events: int = MAX_LOOKUP_EVENTS,
    max_aggregates: int = MAX_AGGREGATE_ROWS,
) -> LookupResult:
    """Look up events from *ip* with their accounts and user agents."""
    subject = _visible_events(viewer).filter(ip_address=ip)
    events, total, truncated = _load_events(subject, max_events)
    ips = [Aggregate(value=ip, count=total)] if total else []
    return LookupResult(
        mode="ip",
        subject=ip,
        events=events,
        ips=ips,
        user_agents=_aggregate(subject, "user_agent", max_aggregates),
        accounts=_aggregate(subject, "username", max_aggregates),
        total_events=total,
        truncated=truncated,
    )


def lookup_ua(
    user_agent: str,
    *,
    viewer: object | None = None,
    max_events: int = MAX_LOOKUP_EVENTS,
    max_aggregates: int = MAX_AGGREGATE_ROWS,
) -> LookupResult:
    """Look up events with *user_agent*, with their accounts and IP addresses."""
    subject = _visible_events(viewer).filter(user_agent=user_agent)
    events, total, truncated = _load_events(subject, max_events)
    user_agents = [Aggregate(value=user_agent, count=total)] if total else []
    return LookupResult(
        mode="ua",
        subject=user_agent,
        events=events,
        ips=_aggregate(subject, "ip_address", max_aggregates),
        user_agents=user_agents,
        accounts=_aggregate(subject, "username", max_aggregates),
        total_events=total,
        truncated=truncated,
    )
