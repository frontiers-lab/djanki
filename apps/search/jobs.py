"""Search reindex background jobs (ADR 0060).

``create_revision`` emits ``revision.after_create`` exactly once inside the write
transaction, alongside the ``revision.created`` outbox event. Search subscribes to
that synchronous hook instead of consuming outbox rows, so the outbox relay's
at-least-once retries cannot enqueue a second job for the same revision. The job
itself is idempotent: it pushes the page's current state, and the handler is a
no-op when the Rust search service is not configured.
"""

from __future__ import annotations

from typing import Any

from apps.core.services.jobs import enqueue, register_job_handler
from apps.search.services.remote import push_page

SEARCH_REINDEX_JOB = "search.reindex"
"""Job type that pushes one page's current state to the remote search index."""


def enqueue_search_reindex(*, page_id: int, revision_id: int, **_: Any) -> None:
    """Enqueue one reindex job from the ``revision.after_create`` hook.

    The job is written in the revision's transaction, so a rejected edit leaves no
    job and a committed edit always has exactly one. ``revision_id`` is carried for
    traceability; the handler pushes the page's then-current revision.
    """
    enqueue(SEARCH_REINDEX_JOB, {"page_id": page_id, "revision_id": revision_id})


def run_search_reindex(payload: dict[str, Any]) -> None:
    """Push one page to the remote search index.

    Raises:
        ValueError: If ``payload`` does not carry an integer ``page_id``.
    """
    page_id = payload.get("page_id")
    if not isinstance(page_id, int) or isinstance(page_id, bool):
        raise ValueError("search.reindex payload needs an integer page_id")
    push_page(page_id)


def register_search_jobs() -> None:
    """Register the search job handler. Called from ``SearchConfig.ready()``."""
    register_job_handler(SEARCH_REINDEX_JOB, run_search_reindex)


__all__ = [
    "SEARCH_REINDEX_JOB",
    "enqueue_search_reindex",
    "register_search_jobs",
    "run_search_reindex",
]
