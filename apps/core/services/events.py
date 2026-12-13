"""Transactional outbox event recording (ADR 0014 phase 2).

Write services call :func:`record_event` inside their existing
``transaction.atomic()`` block, so the event and the domain change commit or roll
back together. Delivery is the relay's job (``relay_outbox``); nothing here talks
to a broker.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from apps.core.constants import ContentModel
from apps.core.models.outbox import OutboxEvent
from apps.core.services.content import canonicalize

EVENT_ENVELOPE_VERSION = 1
"""Version of the event envelope documented in ``docs/contracts/events-v1.md``."""

REVISION_CREATED = "revision.created"
REVISION_DELETED = "revision.deleted"
REVISION_RESTORED = "revision.restored"
PAGE_DELETED = "page.deleted"
PAGE_RESTORED = "page.restored"


def record_event(
    *,
    event_type: str,
    aggregate_type: str,
    aggregate_id: int | str,
    data: dict[str, Any],
    event_version: int = EVENT_ENVELOPE_VERSION,
) -> OutboxEvent:
    """Append one outbox event inside the caller's transaction.

    The payload is stored as canonical JSON so the same data always serializes
    identically, matching the content canonicalization rules.
    """
    return OutboxEvent.objects.create(
        event_type=event_type,
        event_version=event_version,
        aggregate_type=aggregate_type,
        aggregate_id=str(aggregate_id),
        payload=canonicalize(data, ContentModel.JSON),
    )


def revision_created_payload(
    *,
    page_id: int,
    revision_id: int,
    page_rev_number: int,
    parent_revision_id: int | None,
    namespace: int,
    title: str,
    main_sha1: str,
    properties_sha1: str,
    actor: str,
    comment: str,
    minor: bool,
    bot: bool,
    tags: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Return the ``revision.created`` payload consumed by indexers and readers.

    ``tags`` is additive within event version 1: older consumers ignore the field.
    """
    return {
        "page_id": page_id,
        "revision_id": revision_id,
        "page_rev_number": page_rev_number,
        "parent_revision_id": parent_revision_id,
        "namespace": namespace,
        "title": title,
        "main_sha1": main_sha1,
        "properties_sha1": properties_sha1,
        "actor": actor,
        "comment": comment,
        "minor": minor,
        "bot": bot,
        "tags": list(tags or []),
    }


def page_lifecycle_payload(*, page_id: int) -> dict[str, Any]:
    """Return the payload for ``page.deleted`` / ``page.restored``."""
    return {"page_id": page_id}


def revision_visibility_payload(
    *, page_id: int, revision_id: int, suppressed: bool, reason: str = ""
) -> dict[str, Any]:
    """Return the payload for ``revision.deleted`` / ``revision.restored``."""
    payload: dict[str, Any] = {
        "page_id": page_id,
        "revision_id": revision_id,
        "suppressed": suppressed,
    }
    if reason:
        payload["reason"] = reason
    return payload
