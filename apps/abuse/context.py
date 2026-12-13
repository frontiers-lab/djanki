"""Request-local collectors for warning messages and deferred filter actions.

A ``revision.before_create`` listener runs before the new revision row exists, so
the abuse subsystem cannot apply the ``tag`` action at that point. Instead the
filter queues tag names in a :class:`~contextvars.ContextVar`; the paired
``revision.after_create`` listener reads and clears the queue once the revision is
durable. The same mechanism carries ``warn`` messages back to the browser view
without changing the typed-hook payload or the revision service's API.

Collectors are process-local and task-local, exactly like the hooks themselves.
When no collector is active (for example through the REST API or a management
command) warnings are simply not displayed; the filter's log row and hit counter
still record the match.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

_WARNINGS: ContextVar[list[str] | None] = ContextVar("abuse_filter_warnings", default=None)
"""Warnings collected for the active write, or ``None`` outside a collector."""

_PENDING_TAGS: ContextVar[dict[int, list[str]] | None] = ContextVar(
    "abuse_filter_pending_tags", default=None
)
"""Tag names queued for a page and not yet applied by ``revision.after_create``."""


@contextmanager
def collect_abuse_warnings() -> Iterator[list[str]]:
    """Collect ``warn`` messages produced by the block of code under the context.

    The yielded list is filled while the write service runs. It is safe to nest
    contexts: each one starts empty and restores the previous collector on exit.
    """
    warnings: list[str] = []
    token = _WARNINGS.set(warnings)
    try:
        yield warnings
    finally:
        _WARNINGS.reset(token)


def add_warning(message: str) -> None:
    """Append one warning to the active collector, ignoring duplicates.

    Does nothing when no :func:`collect_abuse_warnings` context is active.
    """
    warnings = _WARNINGS.get()
    if warnings is None or not message:
        return
    if message not in warnings:
        warnings.append(message)


def queue_tags(page_id: int, tags: Sequence[str]) -> None:
    """Queue filter tags for the revision that ``page_id`` is about to receive."""
    pending = _PENDING_TAGS.get()
    if pending is None:
        pending = {}
        _PENDING_TAGS.set(pending)
    current = pending.setdefault(page_id, [])
    for tag in tags:
        if tag not in current:
            current.append(tag)


def discard_tags(page_id: int) -> None:
    """Forget any tags left for ``page_id`` by an earlier aborted revision.

    A before-listener queues tags, but an exception later in the transaction can
    prevent the after-listener from consuming them. Clearing the slot at the start
    of the next revision on that page prevents a stale system tag from being
    applied to an unrelated edit in a long-lived worker thread.
    """
    pending = _PENDING_TAGS.get()
    if not pending:
        return
    pending.pop(page_id, None)
    if not pending:
        _PENDING_TAGS.set(None)


def take_tags(page_id: int) -> tuple[str, ...]:
    """Return and forget the tags queued for ``page_id``.

    The paired after-action listener calls this once the revision is durable.
    """
    pending = _PENDING_TAGS.get()
    if not pending:
        return ()
    tags = tuple(pending.pop(page_id, ()))
    if not pending:
        _PENDING_TAGS.set(None)
    return tags


def clear_abuse_context() -> None:
    """Reset both collectors. Intended for tests and long-lived workers."""
    _WARNINGS.set(None)
    _PENDING_TAGS.set(None)


__all__ = [
    "add_warning",
    "clear_abuse_context",
    "collect_abuse_warnings",
    "discard_tags",
    "queue_tags",
    "take_tags",
]
