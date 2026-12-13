"""Account renaming (the MediaWiki Renameuser equivalent, ADR 0042)."""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db import transaction

from apps.core.exceptions import InvalidTitle, PageNotFound, PermissionDenied, TitleConflict
from apps.core.hooks import emit_operation
from apps.core.models import (
    ChangeTag,
    MergeProposal,
    MergeProposalItem,
    PageProtection,
    ParagraphLock,
    ProtectionLog,
    Revision,
    RevisionTag,
)
from apps.core.namespaces import USER, USER_TALK
from apps.core.permissions import require
from apps.core.selectors import get_active_binding
from apps.core.services.moves import move_page
from apps.core.titles import normalize_title
from apps.special.models import OperationLog
from apps.user.exceptions import (
    InvalidRegistration,
    InvalidUserRename,
    UserNotFound,
)
from apps.user.models import AuthEvent, Block, GroupGrant, WikiUser
from apps.user.services.accounts import validate_username


@dataclass
class RenameResult:
    """The outcome of one account rename.

    ``moved_pages`` and ``skipped_pages`` list the user and user-talk page titles
    that were moved or left in place (because the page was deleted, already
    occupied, or not movable by the performer). Missing pages appear in neither.
    """

    user: WikiUser
    old_username: str
    new_username: str
    moved_pages: list[str] = field(default_factory=list)
    skipped_pages: list[str] = field(default_factory=list)


_USER_PAGE_NAMESPACES = (USER, USER_TALK)
"""Namespaces whose page is moved with the account (``User:`` and ``User talk:``)."""


def _update_name_snapshots(*, user: WikiUser, new_username: str) -> None:
    """Rewrite user-facing denormalized username columns for ``user``.

    Foreign keys already point at the surviving row, so only text snapshots need a
    write. Page content, edit summaries and other free-text history are deliberately
    left untouched.
    """
    Revision.objects.filter(author=user).update(author_name=new_username)
    Revision.objects.filter(patrolled_by=user).update(patrolled_by_name=new_username)

    OperationLog.objects.filter(actor=user).update(actor_name=new_username)
    # User-targeted log rows store the display name in ``target_title``. Hidden
    # rows have no target id and keep their ``(hidden)`` placeholder.
    OperationLog.objects.filter(target_type="user", target_id=user.pk).update(
        target_title=new_username
    )

    Block.objects.filter(blocked_by=user).update(blocked_by_name=new_username)
    Block.objects.filter(unblocked_by=user).update(unblocked_by_name=new_username)
    GroupGrant.objects.filter(granted_by=user).update(granted_by_name=new_username)
    GroupGrant.objects.filter(revoked_by=user).update(revoked_by_name=new_username)

    PageProtection.objects.filter(set_by=user).update(set_by_name=new_username)
    ProtectionLog.objects.filter(changed_by=user).update(changed_by_name=new_username)
    ParagraphLock.objects.filter(holder=user).update(holder_name=new_username)
    MergeProposal.objects.filter(proposer=user).update(proposer_name=new_username)
    MergeProposalItem.objects.filter(decided_by=user).update(decided_name=new_username)
    ChangeTag.objects.filter(defined_by=user).update(defined_by_name=new_username)
    RevisionTag.objects.filter(applied_by=user).update(applied_by_name=new_username)
    AuthEvent.objects.filter(user=user).update(username=new_username)


def _move_user_pages(
    *,
    result: RenameResult,
    performer,
    reason: str,
) -> None:
    """Move ``User:<old>`` and ``User talk:<old>`` to the renamed title, if present.

    Missing pages are skipped silently. Deleted pages, redirects, occupied target
    titles and pages the performer may not move are recorded in ``skipped_pages``
    instead of aborting the rename; the account change remains atomic either way.
    """
    move_reason = reason or (f"Renamed user {result.old_username} to {result.new_username}")
    for namespace in _USER_PAGE_NAMESPACES:
        old_title = normalize_title(result.old_username, namespace)
        binding = get_active_binding(namespace, old_title.key)
        if binding is None:
            continue
        page = binding.page
        if page.is_deleted or page.current_revision_id is None:
            result.skipped_pages.append(old_title.full_title)
            continue
        try:
            move_page(
                page_id=page.pk,
                new_title=result.new_username,
                author=performer,
                base_revid=page.current_revision_id,
                reason=move_reason,
                create_redirect=False,
            )
        except (InvalidTitle, PageNotFound, PermissionDenied, TitleConflict):
            result.skipped_pages.append(old_title.full_title)
        else:
            result.moved_pages.append(old_title.full_title)


@transaction.atomic
def rename_user(
    *,
    user: WikiUser,
    new_username: str,
    performer,
    reason: str = "",
    move_pages: bool = True,
) -> RenameResult:
    """Rename ``user`` to ``new_username`` and update display-name snapshots.

    Requires ``user.change_user_rights`` (bureaucrat or superuser). The account row
    keeps its primary key, credentials, groups, blocks and session bindings; only
    the username and the denormalized display columns change. ``FOREIGN KEY``
    references need no rewrite.

    With ``move_pages=True`` the account's ``User:`` and ``User talk:`` pages are
    moved through the normal page-move service without leaving redirects. Missing
    pages are skipped; pages that cannot be moved are reported in the result. Page
    content, edit summaries and other history text are never rewritten.

    Raises:
        InvalidUserRename: If ``new_username`` is empty, too long, taken or equal to
            the current name.
        UserNotFound: If ``user`` has no persisted row.
        PermissionDenied: If ``performer`` lacks ``user.change_user_rights``.
    """
    require(performer, "change_user_rights")

    user_id = getattr(user, "pk", None)
    if user_id is None:
        raise UserNotFound(details={"user_id": None})
    locked = WikiUser.objects.select_for_update().filter(pk=user_id).first()
    if locked is None:
        raise UserNotFound(details={"user_id": user_id})

    old_username = locked.get_username()
    try:
        clean_username = validate_username(new_username, exclude_user=locked)
    except InvalidRegistration as exc:
        raise InvalidUserRename(exc.message) from exc
    if clean_username.casefold() == old_username.casefold():
        raise InvalidUserRename("The new username is the same as the current one.")

    locked.username = clean_username
    locked.save(update_fields=["username"])
    _update_name_snapshots(
        user=locked,
        new_username=clean_username,
    )

    result = RenameResult(user=locked, old_username=old_username, new_username=clean_username)
    if move_pages:
        _move_user_pages(result=result, performer=performer, reason=reason)

    emit_operation(
        "user.renamed",
        target_type="user",
        target_id=locked.pk,
        actor=performer,
        target_title=clean_username,
        reason=reason,
        details={
            "old_username": old_username,
            "new_username": clean_username,
            "moved_pages": result.moved_pages,
            "skipped_pages": result.skipped_pages,
        },
    )
    return result
