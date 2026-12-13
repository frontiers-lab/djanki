"""Hook handlers that project domain events into in-app notifications.

Handlers never raise into the write path: a notification failure must not roll
back content, a block or a rollback. Each handler uses a savepoint so a database
error leaves the caller's transaction usable.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import transaction

from apps.core.models.revision import Revision
from apps.echo.models import NotificationType
from apps.echo.services.notifications import create_notification, notify_watched_revision

logger = logging.getLogger(__name__)


def _revision_for(revision_id: object) -> Revision | None:
    """Return a revision with its page and author loaded, or ``None``."""
    if not isinstance(revision_id, int):
        return None
    return Revision.objects.select_related("page", "author").filter(pk=revision_id).first()


def _title_for(revision: Revision) -> str:
    """Return the page's display title or a stable fallback."""
    return revision.page.primary_title or f"Page {revision.page_id}"


def on_revision_created(*, revision_id: object = None, actor=None, **_kwargs: Any) -> None:
    """Create in-app notifications for watchers after a revision is durable."""
    try:
        with transaction.atomic():
            revision = _revision_for(revision_id)
            if revision is not None:
                notify_watched_revision(
                    page=revision.page,
                    revision=revision,
                    actor=actor,
                )
    except Exception:  # noqa: BLE001 - notifications must not break an edit
        logger.exception("Could not create watch notifications for revision %s", revision_id)


def on_patrol(
    *,
    target_type: str = "",
    target_id: object = None,
    actor=None,
    details: dict[str, Any] | None = None,
    **_kwargs: Any,
) -> None:
    """Notify a revision's author that someone patrolled it."""
    if target_type != "revision" or not isinstance(target_id, int):
        return
    if not isinstance(details, dict) or not details.get("patrolled"):
        return
    try:
        with transaction.atomic():
            revision = _revision_for(target_id)
            if revision is None or revision.author_id is None or revision.suppressed:
                return
            page = revision.page
            if page.is_deleted or page.is_suppressed or revision.deleted:
                return
            author = revision.author
            if author is None:
                return
            title = _title_for(revision)
            create_notification(
                recipient=author,
                notification_type=NotificationType.PATROL,
                title=f"Your edit on {title} was patrolled",
                body=revision.comment or "",
                target_page=page,
                target_page_title=title,
                target_revision=revision,
                actor=actor,
                actor_name=getattr(actor, "get_username", lambda: "")(),
                dedupe_key=f"patrol:{revision.pk}",
                extra={"patrolled": True},
            )
    except Exception:  # noqa: BLE001 - a notification must not break patrol
        logger.exception("Could not create patrol notification for revision %s", target_id)


def on_block(
    *,
    actor=None,
    target=None,
    target_type: str = "",
    reason: str = "",
    expires_at=None,
    autoblock: bool = False,
    **_kwargs: Any,
) -> None:
    """Tell a newly blocked account about the block.

    IP and range blocks have no signed-in recipient, and autoblocks are collateral
    rather than a direct action, so both are ignored. Hidden-user blocks still
    notify the target because the notification is private to that account.
    """
    if target_type != "user" or autoblock:
        return
    if target is None or not getattr(target, "pk", None):
        return
    try:
        with transaction.atomic():
            create_notification(
                recipient=target,
                notification_type=NotificationType.BLOCK,
                title="You have been blocked",
                body=reason or "No reason was given.",
                actor=actor,
                actor_name=getattr(actor, "get_username", lambda: "")(),
                extra={
                    "expires_at": expires_at.isoformat() if expires_at is not None else None,
                    "autoblock": autoblock,
                },
            )
    except Exception:  # noqa: BLE001 - a notification must not break a block
        logger.exception(
            "Could not create block notification for user %s", getattr(target, "pk", None)
        )


def on_rollback(
    *,
    actor=None,
    target_user=None,
    revision_id: object = None,
    summary: str = "",
    **_kwargs: Any,
) -> None:
    """Notify the editor whose consecutive edits were rolled back."""
    if target_user is None or not getattr(target_user, "pk", None):
        return
    if getattr(target_user, "pk", None) == getattr(actor, "pk", None):
        return
    try:
        with transaction.atomic():
            revision = _revision_for(revision_id)
            if revision is None or revision.suppressed or revision.page.is_suppressed:
                return
            if revision.page.is_deleted:
                return
            title = _title_for(revision)
            create_notification(
                recipient=target_user,
                notification_type=NotificationType.ROLLBACK,
                title=f"Your edits on {title} were rolled back",
                body=summary or "",
                target_page=revision.page,
                target_page_title=title,
                target_revision=revision,
                actor=actor,
                actor_name=getattr(actor, "get_username", lambda: "")(),
                dedupe_key=f"rollback:{revision.pk}",
                extra={"revision_id": revision.pk},
            )
    except Exception:  # noqa: BLE001 - a notification must not break a rollback
        logger.exception("Could not create rollback notification for revision %s", revision_id)
