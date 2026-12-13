"""Thanks: one authenticated actor may thank one revision once."""

from __future__ import annotations

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.exceptions import PermissionDenied, RevisionNotFound
from apps.core.hooks import dispatch_hook
from apps.core.models.revision import Revision
from apps.core.permissions import can_review_suppressed, require
from apps.echo.exceptions import (
    AlreadyThanked,
    AnonymousRevision,
    CannotThankSelf,
    ThanksTargetHidden,
)
from apps.echo.models import NotificationType, Thanks
from apps.echo.services.notifications import create_notification


def _actor_can_thank(actor) -> bool:
    """Return whether ``actor`` is a usable signed-in account."""
    return bool(
        getattr(actor, "is_authenticated", False)
        and getattr(actor, "is_active", True)
        and not getattr(actor, "is_deleted", False)
    )


def give_thanks(*, revision_id: int, actor) -> Thanks:
    """Record ``actor``'s thanks for ``revision_id``.

    The caller must be signed in and able to read the revision. Self-thanks,
    thanks for an anonymous revision, deleted/suppressed targets and duplicate
    thanks are rejected. The thanks row, the author's notification and the
    ``revision.thanked`` operation-log row commit together.

    Raises:
        PermissionDenied: If the caller is not a usable signed-in account or may
            not read the page.
        RevisionNotFound: If the revision does not exist or is hidden from the
            caller.
        CannotThankSelf: If the caller authored the revision.
        AnonymousRevision: If the revision has no account to notify.
        AlreadyThanked: If the caller already thanked this revision.
    """
    if not _actor_can_thank(actor):
        raise PermissionDenied(details={"action": "thank"})
    try:
        revision = Revision.objects.select_related("page", "author").get(pk=revision_id)
    except Revision.DoesNotExist as exc:
        raise RevisionNotFound(details={"revid": revision_id}) from exc

    require(actor, "read", revision.page)
    if revision.deleted or revision.page.is_deleted:
        raise ThanksTargetHidden(details={"revid": revision.pk})
    if revision.suppressed and not can_review_suppressed(actor):
        raise ThanksTargetHidden(details={"revid": revision.pk})

    author = revision.author
    if author is None or revision.author_id is None:
        raise AnonymousRevision(details={"revid": revision.pk})
    if author.pk == getattr(actor, "pk", None):
        raise CannotThankSelf(details={"revid": revision.pk})

    with transaction.atomic():
        try:
            thanks, created = Thanks.objects.get_or_create(
                revision=revision,
                actor=actor,
                defaults={"created_at": timezone.now()},
            )
        except IntegrityError as exc:
            raise AlreadyThanked(details={"revid": revision.pk}) from exc
        if not created:
            raise AlreadyThanked(details={"revid": revision.pk})

        page_title = revision.page.primary_title or f"Page {revision.page_id}"
        create_notification(
            recipient=author,
            notification_type=NotificationType.THANKS,
            title=f"{actor.get_username()} thanked your edit on {page_title}",
            body=revision.comment or "",
            target_page=revision.page,
            target_page_title=page_title,
            target_revision=revision,
            actor=actor,
            actor_name=actor.get_username(),
            dedupe_key=f"thanks:{thanks.pk}",
            extra={"thanks_id": thanks.pk},
        )
        dispatch_hook(
            "operation",
            event="revision.thanked",
            target_type="revision",
            target_id=revision.pk,
            actor=actor,
            target_title=page_title,
            reason="",
            details={
                "thanks_id": thanks.pk,
                "recipient_id": author.pk,
                "recipient_name": author.get_username(),
            },
        )
        return thanks


def thanked_revision_ids(user, revision_ids) -> set[int]:
    """Return the ids from ``revision_ids`` that ``user`` already thanked."""
    ids = list(revision_ids)
    if not ids or not getattr(user, "is_authenticated", False):
        return set()
    return set(
        Thanks.objects.filter(actor=user, revision_id__in=ids).values_list(
            "revision_id",
            flat=True,
        )
    )


__all__ = ["give_thanks", "thanked_revision_ids"]
