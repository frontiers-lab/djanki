"""Abuse-filter evaluation at the revision boundary.

``apps.abuse`` registers two listeners on the typed hook registry:

``revision.before_create``
    Builds the edit context once, compiles enabled rules from the cache, records
    hits and log rows, queues ``tag`` actions, and raises
    :class:`~apps.abuse.exceptions.AbuseFilterBlocked` when a matched filter has
    the ``block`` action. With no filters enabled it returns the draft untouched.

``revision.after_create``
    Applies the tags queued by the matching filters, because the revision row and
    its slots must exist first.

The listener never executes administrator-supplied code: rules are parsed into the
closed syntax tree in :mod:`apps.abuse.rules`. A malformed row written directly
through the ORM is skipped with a warning rather than breaking every edit.
"""

from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass
from typing import Any

from django.db.models import F
from django.utils import timezone

from apps.core.exceptions import RevisionStateError
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.services.hooks_helpers import emit_tags_applied
from apps.core.services.revisions import get_revision_state
from common.utils import actor_name

from ..context import add_warning, discard_tags, queue_tags, take_tags
from ..exceptions import AbuseFilterBlocked, AbuseFilterError
from ..models import AbuseFilter, AbuseFilterLog
from ..rules import RuleContext
from .filters import CompiledFilter, filter_cache

logger = logging.getLogger("djanki.abuse")

MAX_DIFF_LINES = 2_000
"""Largest line count diffed precisely; larger edits use whole-text added/removed."""


@dataclass(frozen=True)
class FilterMatch:
    """One enabled filter that accepted the current edit context."""

    definition: AbuseFilter
    compiled: CompiledFilter


def enabled_filters() -> list[AbuseFilter]:
    """Return every enabled filter in stable primary-key order."""
    return list(AbuseFilter.objects.filter(enabled=True).order_by("pk"))


def _compiled_or_none(definition: AbuseFilter) -> CompiledFilter | None:
    """Compile a filter, logging and skipping one whose stored row is invalid."""
    try:
        return filter_cache.get(definition)
    except AbuseFilterError as exc:
        logger.warning("Skipping abuse filter %s (%s): %s", definition.pk, definition.name, exc)
        return None


def _byte_size(text: str) -> int:
    """Return the UTF-8 byte size of ``text``."""
    return len(text.encode("utf-8"))


def changed_text(old: str, new: str) -> tuple[str, str]:
    """Return ``(added_text, removed_text)`` for a main-slot change.

    Changed lines are collected with a line-oriented :class:`difflib.SequenceMatcher`.
    Above :data:`MAX_DIFF_LINES` the whole old and new texts are returned instead,
    which keeps an exceptionally large edit from spending quadratic time in the
    hook while still letting a rule match the new or removed source.
    """
    if old == new:
        return "", ""
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    if max(len(old_lines), len(new_lines)) > MAX_DIFF_LINES:
        return new, old
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    added: list[str] = []
    removed: list[str] = []
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag in {"replace", "delete"}:
            removed.extend(old_lines[old_start:old_end])
        if tag in {"replace", "insert"}:
            added.extend(new_lines[new_start:new_end])
    return "\n".join(added), "\n".join(removed)


def _primary_title(draft: dict[str, object], page: Page) -> str:
    """Return the draft's primary title, falling back to the page projection."""
    properties = draft.get("properties")
    if isinstance(properties, dict):
        titles = properties.get("titles")
        if isinstance(titles, dict):
            primary = titles.get("primary")
            if isinstance(primary, str) and primary:
                return primary
    return page.primary_title or ""


def _current_main(page: Page) -> str:
    """Return the current main-slot text, or an empty string for a new page."""
    revision = page.current_revision
    if revision is None:
        return ""
    try:
        return get_revision_state(revision)["main"].text
    except (RevisionStateError, KeyError):  # pragma: no cover - defensive read
        logger.exception("Could not read page %s for abuse filtering", page.pk)
        return ""


def build_rule_context(
    *,
    page: Page,
    actor: Any,
    draft: dict[str, object],
) -> RuleContext:
    """Build the documented rule facts from the draft and current revision."""
    raw_main = draft.get("main")
    new_main = raw_main if isinstance(raw_main, str) else ""
    old_main = _current_main(page)
    added, removed = changed_text(old_main, new_main)
    raw_summary = draft.get("comment")
    summary = raw_summary if isinstance(raw_summary, str) else ""
    user_groups: frozenset[str] = frozenset()
    user_edit_count = 0
    user_id = getattr(actor, "pk", None)
    if user_id and getattr(actor, "is_authenticated", False):
        user_groups = frozenset(
            name.casefold() for name in actor.groups.values_list("name", flat=True)
        )
        user_edit_count = Revision.objects.filter(author_id=user_id).count()
    return RuleContext(
        title=_primary_title(draft, page),
        namespace=page.namespace,
        added_text=added,
        removed_text=removed,
        summary=summary,
        user_groups=user_groups,
        page_size_delta=_byte_size(new_main) - _byte_size(old_main),
        user_edit_count=user_edit_count,
    )


def _action_label(compiled: CompiledFilter) -> str:
    """Return the most significant action the filter applied."""
    if compiled.actions.block:
        return "block"
    if compiled.actions.warn:
        return "warn"
    if compiled.actions.tags:
        return "tag"
    if compiled.actions.log:
        return "log"
    return "match"


def _log_matches(
    matches: list[FilterMatch], *, actor: Any, page: Page, context: RuleContext
) -> None:
    """Append one log row for every matched filter with a ``log`` action."""
    for match in matches:
        actions = match.compiled.actions
        if not actions.log:
            continue
        AbuseFilterLog.objects.create(
            filter=match.definition,
            filter_name=match.definition.name,
            action=_action_label(match.compiled),
            user=actor if getattr(actor, "pk", None) else None,
            user_name=actor_name(actor),
            page_id=page.pk,
            page_title=context.title,
            matched_rule=match.definition.rule,
            details={
                "actions": list(actions.tokens),
                "summary": context.summary,
                "namespace": context.namespace,
                "page_size_delta": context.page_size_delta,
                "user_edit_count": context.user_edit_count,
            },
            hidden=actions.hidden,
            created_at=timezone.now(),
        )


def _blocking_message(matches: list[FilterMatch]) -> str:
    """Return the first blocking filter's warning text or a default message."""
    for match in matches:
        if match.compiled.actions.block:
            return (
                match.definition.warning_message.strip()
                or f"This edit was blocked by the abuse filter '{match.definition.name}'."
            )
    return "This edit was blocked by an abuse filter."


def evaluate_revision_before_create(
    value: dict[str, object],
    *,
    page_id: int,
    actor: Any,
    base_revid: int | None,
    content_model: str | None,
) -> dict[str, object] | None:
    """Run enabled filters against a revision draft.

    This is the ``revision.before_create`` hook implementation. It returns ``None``
    so the typed registry leaves the draft unchanged; a filter never rewrites
    source text. A ``block`` action raises :class:`AbuseFilterBlocked`, which
    aborts the surrounding transaction. With no enabled filters the function
    returns without building any edit context.
    """
    definitions = enabled_filters()
    if not definitions:
        discard_tags(page_id)
        return None
    page = Page.objects.filter(pk=page_id).first()
    if page is None:
        discard_tags(page_id)
        return None
    discard_tags(page.pk)
    context = build_rule_context(page=page, actor=actor, draft=dict(value))
    matches: list[FilterMatch] = []
    for definition in definitions:
        compiled = _compiled_or_none(definition)
        if compiled is not None and compiled.rule.matches(context):
            matches.append(FilterMatch(definition=definition, compiled=compiled))
    if not matches:
        return None

    AbuseFilter.objects.filter(pk__in=[match.definition.pk for match in matches]).update(
        hit_count=F("hit_count") + 1
    )
    _log_matches(matches, actor=actor, page=page, context=context)

    if any(match.compiled.actions.block for match in matches):
        blocking = [match for match in matches if match.compiled.actions.block]
        raise AbuseFilterBlocked(
            _blocking_message(matches),
            details={
                "filters": [match.definition.name for match in blocking],
                "filter_ids": [match.definition.pk for match in blocking],
                "rules": [match.definition.rule for match in blocking],
            },
        )

    for match in matches:
        if match.compiled.actions.warn:
            add_warning(
                match.definition.warning_message.strip()
                or f"This edit matched the abuse filter '{match.definition.name}'."
            )
        if match.compiled.actions.tags:
            queue_tags(page.pk, match.compiled.actions.tags)
    return None


def apply_revision_after_create(
    *,
    page_id: int,
    revision_id: int,
    revision_number: int,
    actor: Any,
    summary: str,
    content_model: str | None,
    slots: dict[str, str],
) -> None:
    """Apply tags queued by filters to the newly durable revision.

    Unknown or inactive tags are skipped with a warning: a tag removed after a
    filter was saved must not make every matching edit fail. New applications emit
    ``tag.apply`` with a system reason.
    """
    tags = take_tags(page_id)
    if not tags:
        return
    rows = {tag.name: tag for tag in ChangeTag.objects.filter(name__in=tags, active=True)}
    missing = [tag for tag in tags if tag not in rows]
    if missing:
        logger.warning("Abuse filter tags are unknown or inactive: %s", ", ".join(missing))
    applied: list[str] = []
    for name in tags:
        tag = rows.get(name)
        if tag is None:
            continue
        _, created = RevisionTag.objects.get_or_create(
            revision_id=revision_id,
            tag=tag,
            defaults={
                "applied_by": actor if getattr(actor, "pk", None) else None,
                "applied_by_name": actor_name(actor),
                "applied_at": timezone.now(),
            },
        )
        if created:
            applied.append(name)
    if applied:
        emit_tags_applied(
            revision_id=revision_id,
            tags=applied,
            actor=actor,
            reason="abuse filter",
        )


__all__ = [
    "FilterMatch",
    "apply_revision_after_create",
    "build_rule_context",
    "changed_text",
    "enabled_filters",
    "evaluate_revision_before_create",
]
