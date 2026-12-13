"""Emission helpers for the typed service-boundary hook contracts.

Feature services import these instead of assembling the same payload mappings in
several places. The helpers are intentionally thin: they import no models, perform
no permission checks and touch no database state, so they can run at any point
inside a service's ``transaction.atomic()`` block.

Phase E1 ships the contracts and helpers; the services that own each mutation
wire them in phase E2. Raising :class:`common.hooks.HookVeto` from a before-action
listener aborts the surrounding transaction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from common.hooks import apply_filters, emit

REVISION_DRAFT_KEYS = ("main", "properties", "comment", "content_model")
"""Keys a ``revision.before_create`` draft contains and may replace."""


def build_revision_draft(
    *,
    main: str,
    properties: Mapping[str, object],
    comment: str = "",
    content_model: str | None = None,
) -> dict[str, object]:
    """Build the canonical draft mapping passed to ``revision.before_create``."""
    return {
        "main": main,
        "properties": dict(properties),
        "comment": comment,
        "content_model": content_model,
    }


def apply_revision_before_create(
    draft: Mapping[str, object],
    *,
    page_id: int,
    actor: object,
    base_revid: int | None,
) -> dict[str, object]:
    """Run the ``revision.before_create`` filter and return the effective draft.

    Call this before slot contents are canonicalized so a listener can transform
    the source text, properties or comment. A listener that raises
    :class:`~common.hooks.HookVeto` aborts the write.
    """
    result = apply_filters(
        "revision.before_create",
        dict(draft),
        page_id=page_id,
        actor=actor,
        base_revid=base_revid,
        content_model=draft.get("content_model"),
    )
    return dict(result)


def emit_revision_after_create(
    *,
    page_id: int,
    revision_id: int,
    revision_number: int,
    actor: object,
    summary: str = "",
    content_model: str | None = None,
    slots: Mapping[str, str] | None = None,
) -> None:
    """Emit ``revision.after_create`` once the revision and projections are durable."""
    emit(
        "revision.after_create",
        page_id=page_id,
        revision_id=revision_id,
        revision_number=revision_number,
        actor=actor,
        summary=summary,
        content_model=content_model,
        slots=dict(slots or {}),
    )


def emit_page_before_delete(
    *,
    page_id: int,
    actor: object,
    reason: str = "",
    base_revid: int | None = None,
    revision_id: int | None = None,
) -> None:
    """Emit ``page.delete`` before the soft-delete mutation."""
    emit(
        "page.delete",
        page_id=page_id,
        actor=actor,
        reason=reason,
        base_revid=base_revid,
        revision_id=revision_id,
    )


def emit_page_before_restore(
    *,
    page_id: int,
    actor: object,
    reason: str = "",
    base_revid: int | None = None,
    revision_id: int | None = None,
) -> None:
    """Emit ``page.restore`` before the restore mutation."""
    emit(
        "page.restore",
        page_id=page_id,
        actor=actor,
        reason=reason,
        base_revid=base_revid,
        revision_id=revision_id,
    )


def emit_block_before_create(
    *,
    actor: object,
    target: object,
    target_type: str,
    reason: str = "",
    expires_at: Any = None,
    autoblock: bool = False,
) -> None:
    """Emit ``block.create`` before a block row is written."""
    emit(
        "block.create",
        actor=actor,
        target=target,
        target_type=target_type,
        reason=reason,
        expires_at=expires_at,
        autoblock=autoblock,
    )


def emit_block_before_lift(
    *,
    actor: object,
    target: object,
    target_type: str,
    reason: str = "",
) -> None:
    """Emit ``block.lift`` before a block is lifted."""
    emit(
        "block.lift",
        actor=actor,
        target=target,
        target_type=target_type,
        reason=reason,
    )


def emit_protection_before_change(
    *,
    page_id: int,
    actor: object,
    action: str,
    level: str | None,
    expires_at: Any = None,
    cascade: bool = False,
    reason: str = "",
) -> None:
    """Emit ``protection.change`` before a protection row is updated."""
    emit(
        "protection.change",
        page_id=page_id,
        actor=actor,
        action=action,
        level=level,
        expires_at=expires_at,
        cascade=cascade,
        reason=reason,
    )


def emit_tags_applied(
    *,
    revision_id: int,
    tags: Sequence[str],
    actor: object,
    reason: str = "",
) -> None:
    """Emit ``tag.apply`` after change tags are written."""
    emit(
        "tag.apply",
        revision_id=revision_id,
        tags=tuple(tags),
        actor=actor,
        reason=reason,
    )


def emit_tags_removed(
    *,
    revision_id: int,
    tags: Sequence[str],
    actor: object,
    reason: str = "",
) -> None:
    """Emit ``tag.remove`` after change tags are removed."""
    emit(
        "tag.remove",
        revision_id=revision_id,
        tags=tuple(tags),
        actor=actor,
        reason=reason,
    )


def filter_email_envelope(
    envelope: Mapping[str, object],
    *,
    actor: object | None = None,
    kind: str = "user",
) -> dict[str, object]:
    """Run the ``email.send`` filter and return the effective envelope.

    The expected keys are ``to``, ``subject``, ``body``, ``from_email``,
    ``reply_to`` and ``headers``. Raise :class:`~common.hooks.HookVeto` to block
    delivery or return a replacement mapping to rewrite it.
    """
    result = apply_filters("email.send", dict(envelope), actor=actor, kind=kind)
    return dict(result)


def emit_rollback_performed(
    *,
    page_id: int,
    actor: object,
    target_user: object,
    revision_id: int,
    reverted_revision_ids: Sequence[int],
    summary: str = "",
) -> None:
    """Emit ``rollback.perform`` after the restoring revision is durable."""
    emit(
        "rollback.perform",
        page_id=page_id,
        actor=actor,
        target_user=target_user,
        revision_id=revision_id,
        reverted_revision_ids=tuple(reverted_revision_ids),
        summary=summary,
    )


def apply_parser_before_parse(
    text: str,
    *,
    content_model: str | None = None,
    page: object | None = None,
    context_title: str = "",
    user: object | None = None,
) -> str:
    """Run the ``parser.before_parse`` source-text filter."""
    result = apply_filters(
        "parser.before_parse",
        text,
        content_model=content_model,
        page=page,
        context_title=context_title,
        user=user,
    )
    return str(result)


def apply_renderer_before_render(
    source: str,
    *,
    content_model: str | None = None,
    page: object | None = None,
    context_title: str = "",
    user: object | None = None,
) -> str:
    """Run the ``renderer.before_render`` expanded-source filter."""
    result = apply_filters(
        "renderer.before_render",
        source,
        content_model=content_model,
        page=page,
        context_title=context_title,
        user=user,
    )
    return str(result)


__all__ = [
    "REVISION_DRAFT_KEYS",
    "apply_parser_before_parse",
    "apply_renderer_before_render",
    "apply_revision_before_create",
    "build_revision_draft",
    "emit_block_before_create",
    "emit_block_before_lift",
    "emit_page_before_delete",
    "emit_page_before_restore",
    "emit_protection_before_change",
    "emit_revision_after_create",
    "emit_rollback_performed",
    "emit_tags_applied",
    "emit_tags_removed",
    "filter_email_envelope",
]
