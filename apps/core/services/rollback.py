"""MediaWiki-style rollback of one user's consecutive edits (ADR 0031).

Rollback is a moderation shortcut: it reverts the most recent contiguous run of
revisions by one target user and restores the page state immediately before that
run as a new revision. The restoring revision is authored by the performer, carries
the ``rollback`` change tag, and is recorded in the operation log and the typed
``rollback.perform`` hook. It never rewrites history and never touches revisions by
other editors.
"""

from __future__ import annotations

from django.db import transaction
from django.utils.translation import gettext

from common.utils import actor_name
from apps.core.constants import SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    PageNotFound,
    PermissionDenied,
    RevisionStateError,
    RollbackError,
)
from apps.core.hooks import dispatch_hook
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.permissions import can_review_suppressed, require
from apps.core.services.hooks_helpers import emit_rollback_performed
from apps.core.services.pages import _apply_redirect_target
from apps.core.services.revisions import (
    create_revision,
    edit_conflict,
    get_revision_state,
)
from apps.core.services.results import WriteResult

ROLLBACK_TAG = "rollback"
"""Built-in change tag applied to every revision created by a rollback."""

DEFAULT_ROLLBACK_SUMMARY = "Reverted edits by %(user)s to last revision by %(author)s"
"""Standard edit summary template, translated at call time."""


def _actor_is_bot(actor) -> bool:
    """Return whether the performer holds the bot right."""
    return bool(getattr(actor, "is_authenticated", False) and actor.has_perm("user.bot"))


def _target_label(target_user) -> str:
    """Return a stable name for the rollback target."""
    return str(
        getattr(target_user, "username", "")
        or getattr(target_user, "get_username", lambda: "")()
        or actor_name(target_user)
    )


def _contiguous_run(page: Page, target_user) -> tuple[list[Revision], Revision | None]:
    """Return the target user's newest contiguous revisions and the state before them.

    The walk starts at the page's current revision and stops at the first revision
    authored by someone else. ``restore`` is that stopping revision, or ``None`` when
    the run reaches the page's first revision. One ordered query serves the whole
    walk, so the cost does not grow with additional revisions below the stop point.
    """
    run: list[Revision] = []
    restore: Revision | None = None
    queryset = page.revisions.select_related("author").order_by("-page_rev_number")
    for revision in queryset.iterator():
        if revision.author_id == target_user.pk:
            run.append(revision)
            continue
        restore = revision
        break
    return run, restore


def rollback_page(
    *,
    page_id: int,
    actor,
    target_user,
    base_revid: int,
    summary: str = "",
) -> WriteResult[Revision]:
    """Revert the newest contiguous run of ``target_user``'s edits on a page.

    ``target_user`` must author the page's current revision. The service walks back
    over consecutive revisions by that user and creates a new revision that reuses
    the ``main``, ``properties`` and additional slot content of the revision
    immediately before the run. Everything (revision, tag, projections and log)
    commits in one transaction.

    ``base_revid`` is mandatory; a stale value raises :class:`EditConflict`. The
    default summary is ``Reverted edits by <user> to last revision by <author>``.
    A performer with the ``user.bot`` right gets a bot-flagged revision.

    Raises:
        PageNotFound: If the page does not exist.
        PermissionDenied: If the performer cannot roll back on this page.
        EditConflict: If ``base_revid`` is not the page's current revision.
        RollbackError: If the top revision is not by ``target_user``, or the run
            reaches the page's first revision.
        ContentValidationError: If ``summary`` exceeds the revision comment limit.
        UnknownTag: If the ``rollback`` change tag is not registered.
        InactiveTag: If the ``rollback`` change tag has been deactivated.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    if target_user is None or getattr(target_user, "pk", None) is None:
        raise RollbackError("A rollback target user is required")

    requested_summary = summary.strip()
    if len(requested_summary) > 255:
        raise ContentValidationError("The rollback summary must be at most 255 characters")

    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc

        # Rollback is an edit-shaped action: reuse the edit checks so blocks,
        # namespace rules, deletion and edit protection behave exactly like a save.
        require(actor, "edit", page)
        require(actor, "rollback", page)
        if page.is_deleted or page.is_suppressed:
            raise PermissionDenied("Cannot edit a deleted or suppressed page")
        if page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)

        current = page.current_revision
        if current is None:
            raise RevisionStateError("The page has no current revision")
        if current.author_id != target_user.pk:
            raise RollbackError(
                "The newest revision was not made by the requested user",
                details={
                    "page_id": page.pk,
                    "current_revid": current.pk,
                    "target_user_id": target_user.pk,
                },
            )

        reverted, restore = _contiguous_run(page, target_user)
        if restore is None:
            raise RollbackError(
                "Cannot roll back a user's edits that reach the page's first revision",
                details={"page_id": page.pk, "target_user_id": target_user.pk},
            )
        if not can_review_suppressed(actor) and restore.suppressed:
            raise PermissionDenied(
                "Cannot restore content from a suppressed revision without the suppress right"
            )

        restore_state = get_revision_state(restore)
        properties = restore_state[SlotRole.PROPERTIES].as_json()
        additional_slots = {
            role: content
            for role, content in restore_state.items()
            if role not in (SlotRole.MAIN, SlotRole.PROPERTIES)
        }

        if requested_summary:
            comment = requested_summary
        else:
            comment = gettext(DEFAULT_ROLLBACK_SUMMARY) % {
                "user": _target_label(target_user),
                "author": restore.author_name or gettext("Unknown"),
            }

        revision = create_revision(
            page=page,
            author=actor,
            main_content=restore_state[SlotRole.MAIN],
            properties_content=restore_state[SlotRole.PROPERTIES],
            comment=comment,
            bot=_actor_is_bot(actor),
            base_revid=base_revid,
            additional_slots=additional_slots,
            tags=[ROLLBACK_TAG],
        ).value

        _apply_redirect_target(page, properties)
        page.refresh_from_db(fields=["current_revision", "redirect_target", "updated_at"])
        revision_ids = [revision_item.pk for revision_item in reverted]

        emit_rollback_performed(
            page_id=page.pk,
            actor=actor,
            target_user=target_user,
            revision_id=revision.pk,
            reverted_revision_ids=revision_ids,
            summary=comment,
        )
        # ``page.rolled_back`` is an operation-log event, not a separately declared
        # lifecycle action; dispatch the shared normalized envelope directly.
        dispatch_hook(
            "operation",
            event="page.rolled_back",
            target_type="page",
            target_id=page.pk,
            actor=actor,
            target_title=page.primary_title or "",
            reason=comment,
            details={
                "revision_id": revision.pk,
                "revision_number": revision.page_rev_number,
                "target_user_id": target_user.pk,
                "target_user_name": _target_label(target_user),
                "reverted_revision_ids": revision_ids,
                "tags": [ROLLBACK_TAG],
            },
        )
        return WriteResult(revision)


__all__ = ["DEFAULT_ROLLBACK_SUMMARY", "ROLLBACK_TAG", "rollback_page"]
