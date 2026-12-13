"""Validation, persistence and caching for abuse-filter definitions.

Every definition write is permission-checked (``core.edit_interface``) and runs
inside one transaction. The rule expression and action list are validated before
the row is saved, so an invalid pattern can never become active. A process-local
cache keeps compiled rules hot across edits; Django model signals invalidate the
entry for a filter on save and delete, and the cache also compares a fingerprint
so a change made by another process cannot serve a stale program indefinitely.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Final

from django.db import transaction

from apps.core.exceptions import ContentValidationError
from apps.core.models.tag import ChangeTag
from apps.core.permissions import require

from ..exceptions import AbuseActionError, AbuseFilterError
from ..models import AbuseFilter
from ..rules import CompiledRule, compile_rule

FILTER_NAME_MAX_LENGTH: Final = 255
"""Maximum length of a filter name, matching the model field."""

KNOWN_ACTIONS: Final[frozenset[str]] = frozenset({"warn", "block", "log", "log:hidden"})
"""Actions that take no argument. ``tag:<name>`` is parsed separately."""

LOG_ACTION: Final = "log"
"""Action token that appends a normal log row."""

HIDDEN_LOG_ACTION: Final = "log:hidden"
"""Action token that appends a log row visible only to suppressors."""


@dataclass(frozen=True)
class FilterActions:
    """The normalized actions declared by one filter."""

    tokens: tuple[str, ...]
    warn: bool
    block: bool
    log: bool
    hidden: bool
    tags: tuple[str, ...]

    @property
    def summary(self) -> str:
        """Return the canonical comma-separated action list."""
        return ",".join(self.tokens)


@dataclass(frozen=True)
class CompiledFilter:
    """A filter's compiled rule and parsed actions."""

    rule: CompiledRule
    actions: FilterActions


def parse_actions(raw: str) -> FilterActions:
    """Parse a comma/pipe-separated action list into a normalized value.

    Recognized tokens are ``warn``, ``block``, ``log``, ``log:hidden`` and
    ``tag:<change-tag-name>``. Duplicates are removed while preserving order.
    ``log:hidden`` implies ``log`` but stores the hidden marker.

    Raises:
        AbuseActionError: If the list is empty or contains an unknown action.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise AbuseActionError("An abuse filter needs at least one action")
    parts = raw.replace("|", ",").split(",")
    tokens: list[str] = []
    tags: list[str] = []
    warn = block = log = hidden = False
    for part in parts:
        token = part.strip()
        if not token or token in tokens:
            continue
        lowered = token.lower()
        if lowered == "warn":
            warn = True
            tokens.append("warn")
        elif lowered == "block":
            block = True
            tokens.append("block")
        elif lowered in {"log", "log:hidden"}:
            log = True
            if lowered == "log:hidden":
                hidden = True
                tokens.append("log:hidden")
            else:
                tokens.append("log")
        elif lowered.startswith("tag:"):
            name = token.split(":", 1)[1].strip()
            if not name:
                raise AbuseActionError("A tag action needs a change-tag name, e.g. 'tag:spam'")
            from apps.core.services.tags import validate_tag_name

            try:
                validate_tag_name(name)
            except ContentValidationError as exc:
                raise AbuseActionError(f"Invalid change-tag name {name!r}") from exc
            if name not in tags:
                tags.append(name)
                tokens.append(f"tag:{name}")
        else:
            raise AbuseActionError(
                f"Unknown abuse action {token!r}; expected warn, block, log, "
                "log:hidden or tag:<name>"
            )
    if not tokens:
        raise AbuseActionError("An abuse filter needs at least one action")
    return FilterActions(
        tokens=tuple(tokens),
        warn=warn,
        block=block,
        log=log,
        hidden=hidden,
        tags=tuple(tags),
    )


class RuleCache:
    """A thread-safe process-local cache of compiled filter programs."""

    def __init__(self) -> None:
        """Create an empty cache."""
        self._lock = threading.RLock()
        self._entries: dict[int, tuple[tuple[str, str, str], CompiledFilter]] = {}

    def get(self, definition: AbuseFilter) -> CompiledFilter:
        """Return the compiled program for ``definition``, compiling on a miss.

        The stored fingerprint includes the rule, actions and warning message, so
        a definition edited in another process cannot be served stale.
        """
        fingerprint = (definition.rule, definition.actions, definition.warning_message)
        with self._lock:
            entry = self._entries.get(definition.pk)
        if entry is not None and entry[0] == fingerprint:
            return entry[1]
        compiled = CompiledFilter(
            rule=compile_rule(definition.rule),
            actions=parse_actions(definition.actions),
        )
        with self._lock:
            self._entries[definition.pk] = (fingerprint, compiled)
        return compiled

    def invalidate(self, filter_id: int | None = None) -> None:
        """Forget one filter's program, or every program when ``filter_id`` is None."""
        with self._lock:
            if filter_id is None:
                self._entries.clear()
            else:
                self._entries.pop(filter_id, None)

    def is_cached(self, filter_id: int) -> bool:
        """Return whether a program for ``filter_id`` is currently cached."""
        with self._lock:
            return filter_id in self._entries

    def clear(self) -> None:
        """Forget every compiled program. Intended for tests."""
        self.invalidate(None)


filter_cache = RuleCache()
"""The process-wide compiled-filter cache."""

COMPILED_FILTER_CACHE = filter_cache
"""Backwards-friendly alias for :data:`filter_cache`."""


def _validate_definition(*, name: str, rule: str, actions: str) -> FilterActions:
    """Validate a definition and return its parsed actions.

    Raises:
        AbuseFilterError: If the name is empty or too long.
        AbuseActionError: If the action list or a tag is invalid.
        AbuseRuleSyntaxError: If the rule expression is invalid.
    """
    stripped = name.strip()
    if not stripped:
        raise AbuseFilterError("An abuse filter needs a name")
    if len(stripped) > FILTER_NAME_MAX_LENGTH:
        raise AbuseFilterError(
            f"An abuse filter name may be at most {FILTER_NAME_MAX_LENGTH} characters"
        )
    actions_value = parse_actions(actions)
    if len(actions_value.summary) > 255:
        raise AbuseActionError("The normalized action list may be at most 255 characters")
    compile_rule(rule)
    if actions_value.tags:
        rows = {
            row.name: row.active for row in ChangeTag.objects.filter(name__in=actions_value.tags)
        }
        missing = [tag for tag in actions_value.tags if tag not in rows]
        if missing:
            raise AbuseActionError(
                f"Unknown change tag(s): {', '.join(missing)}",
                details={"tags": missing},
            )
        inactive = [tag for tag in actions_value.tags if not rows[tag]]
        if inactive:
            raise AbuseActionError(
                f"Inactive change tag(s): {', '.join(inactive)}",
                details={"tags": inactive},
            )
    return actions_value


def create_abuse_filter(
    *,
    name: str,
    rule: str,
    actions: str,
    description: str = "",
    warning_message: str = "",
    enabled: bool = True,
    actor: object,
) -> AbuseFilter:
    """Create a validated filter definition.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        AbuseFilterError: If the name is empty, too long or already in use.
        AbuseActionError: If an action or tag is invalid.
        AbuseRuleSyntaxError: If the rule expression is invalid.
    """
    require(actor, "edit_interface")
    cleaned = _validate_definition(name=name, rule=rule, actions=actions)
    name_value = name.strip()
    with transaction.atomic():
        if AbuseFilter.objects.filter(name=name_value).exists():
            raise AbuseFilterError(f"An abuse filter named {name_value!r} already exists")
        definition = AbuseFilter.objects.create(
            name=name_value,
            description=description.strip(),
            enabled=bool(enabled),
            rule=rule.strip(),
            actions=cleaned.summary,
            warning_message=warning_message.strip(),
        )
        filter_cache.invalidate(definition.pk)
        return definition


def update_abuse_filter(
    filter_id: int,
    *,
    name: str,
    rule: str,
    actions: str,
    description: str = "",
    warning_message: str = "",
    enabled: bool = True,
    actor: object,
) -> AbuseFilter:
    """Update an existing filter through the same validation as creation.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        AbuseFilterError: If the filter does not exist, or the name is empty,
            too long or already used by another filter.
        AbuseActionError: If an action or tag is invalid.
        AbuseRuleSyntaxError: If the rule expression is invalid.
    """
    require(actor, "edit_interface")
    cleaned = _validate_definition(name=name, rule=rule, actions=actions)
    name_value = name.strip()
    with transaction.atomic():
        try:
            definition = AbuseFilter.objects.select_for_update().get(pk=filter_id)
        except AbuseFilter.DoesNotExist as exc:
            raise AbuseFilterError("No abuse filter has that id") from exc
        if AbuseFilter.objects.filter(name=name_value).exclude(pk=definition.pk).exists():
            raise AbuseFilterError(f"An abuse filter named {name_value!r} already exists")
        definition.name = name_value
        definition.description = description.strip()
        definition.enabled = bool(enabled)
        definition.rule = rule.strip()
        definition.actions = cleaned.summary
        definition.warning_message = warning_message.strip()
        definition.save(
            update_fields=[
                "name",
                "description",
                "enabled",
                "rule",
                "actions",
                "warning_message",
                "updated_at",
            ]
        )
        filter_cache.invalidate(definition.pk)
        return definition


def set_abuse_filter_enabled(*, filter_id: int, enabled: bool, actor: object) -> AbuseFilter:
    """Enable or disable one filter without deleting its history.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        AbuseFilterError: If the filter does not exist.
    """
    require(actor, "edit_interface")
    with transaction.atomic():
        try:
            definition = AbuseFilter.objects.select_for_update().get(pk=filter_id)
        except AbuseFilter.DoesNotExist as exc:
            raise AbuseFilterError("No abuse filter has that id") from exc
        if definition.enabled != bool(enabled):
            definition.enabled = bool(enabled)
            definition.save(update_fields=["enabled", "updated_at"])
        filter_cache.invalidate(definition.pk)
        return definition


def get_abuse_filter(filter_id: int) -> AbuseFilter | None:
    """Return one filter by id, or ``None`` when it does not exist."""
    return AbuseFilter.objects.filter(pk=filter_id).first()


def invalidate_on_filter_save(sender, instance, **kwargs: object) -> None:
    """Drop the cached program whenever a filter row is saved."""
    if instance.pk is not None:
        filter_cache.invalidate(instance.pk)


def invalidate_on_filter_delete(sender, instance, **kwargs: object) -> None:
    """Drop the cached program whenever a filter row is deleted."""
    if instance.pk is not None:
        filter_cache.invalidate(instance.pk)


__all__ = [
    "COMPILED_FILTER_CACHE",
    "CompiledFilter",
    "FilterActions",
    "RuleCache",
    "create_abuse_filter",
    "filter_cache",
    "get_abuse_filter",
    "invalidate_on_filter_delete",
    "invalidate_on_filter_save",
    "parse_actions",
    "set_abuse_filter_enabled",
    "update_abuse_filter",
]
