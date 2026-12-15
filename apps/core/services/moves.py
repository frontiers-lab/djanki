"""Page move, rename and title-swap services."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from apps.core.constants import ContentModel
from apps.core.exceptions import (
    ContentValidationError,
    EditConflict,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    TitleConflict,
)
from apps.core.hooks import emit_operation
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import CATEGORY, FILE
from apps.core.permissions import can_reuse_current_content, require
from apps.core.projections import notify_category_titles_changed
from apps.core.services.blacklists import check_title_allowed
from apps.core.services.content import (
    copy_properties,
    get_or_create_content,
)
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.core.services.rate_limits import check_rate_limit, rate_limits_exempt
from apps.core.services.results import WriteResult
from apps.core.services.tags import parse_tag_names
from apps.core.services.revisions import (
    REQUIRED_SLOT_ROLES,
    create_revision,
    edit_conflict,
    get_revision_state,
)
from apps.core.titles import normalize_title


@dataclass
class MoveResult:
    """The revisions and optional redirect produced by a move."""

    page: Page
    revision: Revision
    old_primary: str
    new_primary: str
    redirect_page: Page | None = None
    target_page: Page | None = None
    target_revision: Revision | None = None


def _find_conflicting_binding(page: Page, key: str):
    return (
        TitleBinding.objects.select_for_update()
        .filter(
            namespace=page.namespace,
            normalized_title=key,
            released_at__isnull=True,
        )
        .exclude(page=page)
        .select_related("page")
        .first()
    )


def _swap_titles(
    *,
    moved_page: Page,
    target_page: Page,
    new_norm,
    old_norm,
    author,
    reason: str,
    tags: Sequence[str] | None = None,
) -> MoveResult:
    """Exchange the primary titles of two pages without creating redirects."""
    locked = {
        page.pk: page
        for page in Page.objects.select_for_update()
        .filter(pk__in=[moved_page.pk, target_page.pk])
        .order_by("id")
    }
    moved = locked[moved_page.pk]
    target = locked[target_page.pk]

    require(author, "move", target)
    require(author, "edit", target)
    target_revision_obj = target.current_revision
    if target.is_deleted or target_revision_obj is None:
        raise PageNotFound(details={"page_id": target.pk})
    if moved.is_suppressed or target.is_suppressed:
        raise PermissionDenied("Cannot swap a suppressed page")
    if not can_reuse_current_content(author, moved) or not can_reuse_current_content(
        author, target
    ):
        raise PermissionDenied("Cannot move a page with a suppressed current revision")

    target_state = get_revision_state(target_revision_obj)
    target_properties = target_state["properties"].as_json()
    target_primary = normalize_title(target_properties["titles"]["primary"], target.namespace)
    if target_primary.key != new_norm.key:
        raise TitleConflict("Swap requires a primary-title conflict")

    moved_revision_obj = moved.current_revision
    if moved_revision_obj is None:
        raise PageNotFound(details={"page_id": moved.pk})

    moved_state = get_revision_state(moved_revision_obj)
    moved_properties = moved_state["properties"].as_json()
    moved_main = moved_state["main"]
    target_main = target_state["main"]

    now = timezone.now()
    for page in (moved, target):
        TitleBinding.objects.filter(
            page=page,
            released_at__isnull=True,
        ).update(
            released_at=now,
            released_revision=page.current_revision_id,
        )

    moved_new_properties = copy_properties(moved_properties)
    moved_new_properties["titles"]["primary"] = new_norm.display
    target_new_properties = copy_properties(target_properties)
    target_new_properties["titles"]["primary"] = old_norm.display

    moved_props_content, _ = get_or_create_content(ContentModel.JSON, moved_new_properties)
    target_props_content, _ = get_or_create_content(ContentModel.JSON, target_new_properties)

    moved_revision = create_revision(
        page=moved,
        author=author,
        main_content=moved_main,
        properties_content=moved_props_content,
        additional_slots={
            role: content
            for role, content in moved_state.items()
            if role not in REQUIRED_SLOT_ROLES
        },
        comment=reason,
        base_revid=moved.current_revision_id,
        tags=tags,
    ).value
    target_revision = create_revision(
        page=target,
        author=author,
        main_content=target_main,
        properties_content=target_props_content,
        additional_slots={
            role: content
            for role, content in target_state.items()
            if role not in REQUIRED_SLOT_ROLES
        },
        comment=reason,
        base_revid=target.current_revision_id,
        tags=tags,
    ).value
    moved.refresh_from_db()
    target.refresh_from_db()
    if moved.namespace == CATEGORY:
        notify_category_titles_changed(
            title_map={
                old_norm.display: new_norm.display,
                target_primary.display: old_norm.display,
            },
            author=author,
        )
        moved.refresh_from_db()
        target.refresh_from_db()
        moved_revision_obj = moved.current_revision
        target_revision_obj = target.current_revision
        if moved_revision_obj is None or target_revision_obj is None:
            raise ContentValidationError("A category swap lost its current revision")
        moved_revision = moved_revision_obj
        target_revision = target_revision_obj

    emit_operation(
        "page.moved",
        target_type="page",
        target_id=moved.pk,
        actor=author,
        target_title=new_norm.display,
        reason=reason,
        details={
            "old_title": old_norm.display,
            "new_title": new_norm.display,
            "swap": True,
            "tags": parse_tag_names(tags),
        },
    )
    emit_operation(
        "page.moved",
        target_type="page",
        target_id=target.pk,
        actor=author,
        target_title=old_norm.display,
        reason=reason,
        details={
            "old_title": target_primary.display,
            "new_title": old_norm.display,
            "swap": True,
            "tags": parse_tag_names(tags),
        },
    )
    return MoveResult(
        page=moved,
        revision=moved_revision,
        old_primary=old_norm.display,
        new_primary=new_norm.display,
        target_page=target,
        target_revision=target_revision,
    )


def move_page(
    *,
    page_id: int,
    new_title: str,
    author,
    base_revid: int,
    reason: str = "",
    create_redirect: bool = True,
    conflict_policy: str = "fail",
    tags: Sequence[str] | None = None,
    request_ip: str | None = None,
) -> WriteResult[MoveResult]:
    """Move a page to a new primary title.

    ``conflict_policy="fail"`` rejects an occupied title. ``"swap"`` exchanges the
    primary titles of two pages when the conflict is primary-vs-primary. Optional
    ``tags`` are applied to the revision(s) the move writes. The move consumes one
    ``move`` rate-limit token; the redirect and title revisions it writes internally
    do not consume an additional ``edit`` token.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    if conflict_policy not in {"fail", "swap"}:
        raise ContentValidationError("Unknown conflict policy")

    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc

        require(author, "move", page)
        if page.namespace == FILE:
            # Renaming a file description page renames the File row too, so
            # the dedicated file-move right applies on every move path.
            require(author, "move_file", page)
        require(author, "edit", page)
        check_rate_limit("move", author, request_ip=request_ip)
        if page.is_deleted:
            raise PermissionDenied("Cannot move a deleted page")
        if page.redirect_target_id is not None:
            raise InvalidTitle("Cannot move a redirect page")
        current_revision = page.current_revision
        if current_revision is None:
            raise EditConflict("The page has no current revision")
        if page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)

        new_norm = normalize_title(new_title, page.namespace)
        if new_norm.namespace != page.namespace:
            raise InvalidTitle("Namespace moves are not supported yet")
        check_title_allowed(new_norm)

        state = get_revision_state(current_revision)
        properties = state["properties"].as_json()
        old_primary = properties["titles"]["primary"]
        old_norm = normalize_title(old_primary, page.namespace)

        conflict = _find_conflicting_binding(page, new_norm.key)
        if conflict is not None:
            if conflict_policy == "swap":
                if page.namespace == FILE:
                    raise InvalidTitle("File title swaps are not supported")
                return WriteResult(
                    _swap_titles(
                        moved_page=page,
                        target_page=conflict.page,
                        new_norm=new_norm,
                        old_norm=old_norm,
                        author=author,
                        reason=reason or f"Swap titles with {conflict.page.primary_title}",
                        tags=tags,
                    )
                )
            raise TitleConflict(
                details={
                    "namespace": page.namespace,
                    "title": new_norm.display,
                    "conflicting_page_id": conflict.page_id,
                }
            )

        new_properties = copy_properties(properties)
        new_properties["titles"]["primary"] = new_norm.display
        with rate_limits_exempt():
            revision = edit_page(
                page_id=page.pk,
                author=author,
                base_revid=base_revid,
                properties=new_properties,
                comment=reason or f"Moved page to {new_norm.display}",
                tags=tags,
            ).value
        page = revision.page
        page.refresh_from_db()

        if page.namespace == CATEGORY and old_norm.display != new_norm.display:
            notify_category_titles_changed(
                title_map={old_norm.display: new_norm.display},
                author=author,
            )
            page.refresh_from_db()
            refreshed_revision = page.current_revision
            if refreshed_revision is None:
                raise ContentValidationError("A category move lost its current revision")
            revision = refreshed_revision

        redirect_page = None
        if create_redirect and new_norm.key != old_norm.key:
            redirect_properties = {
                "schema": 1,
                "titles": {"primary": old_norm.display, "aliases": []},
                "redirect": {"target_page_id": page.pk},
                "categories": [],
                "infobox": {},
            }
            with rate_limits_exempt():
                redirect_page = create_page(
                    title=old_norm.display,
                    main_content=f"#REDIRECT [[{new_norm.full_title}]]",
                    author=author,
                    properties=redirect_properties,
                    namespace=page.namespace,
                    comment=reason or f"Redirect from {old_norm.display}",
                    tags=tags,
                ).value
        emit_operation(
            "page.moved",
            target_type="page",
            target_id=page.pk,
            actor=author,
            target_title=new_norm.display,
            reason=reason,
            details={
                "old_title": old_norm.display,
                "new_title": new_norm.display,
                "tags": parse_tag_names(tags),
            },
        )

        return WriteResult(
            MoveResult(
                page=page,
                revision=revision,
                old_primary=old_norm.display,
                new_primary=new_norm.display,
                redirect_page=redirect_page,
            )
        )


@dataclass
class MergeHistoryResult:
    """The destination and source pages after a history merge."""

    page: Page
    source_page: Page
    revisions_moved: int
    cutoff_revision: Revision


HISTORY_MERGE_TEMP_OFFSET = 1_000_000_000
"""A number above any realistic per-page revision number.

Source revisions are parked at this offset in the destination page before the
originals are shifted and the moved revisions receive their final low numbers.
Using a far-away sentinel avoids a transient ``(page, page_rev_number)`` unique
constraint collision in the middle of the atomic renumbering.
"""


def _revision_is_older(left: Revision, right: Revision) -> bool:
    """Return whether ``left`` precedes ``right`` in creation order.

    ``created_at`` is the user-visible history order; the primary key breaks a tie
    for revisions created in the same clock tick (for example in a test or a batch
    import).
    """
    return (left.created_at, left.pk) < (right.created_at, right.pk)


def merge_history(
    *,
    source_page_id: int,
    destination_page_id: int,
    cutoff_revid: int,
    author,
    base_revid: int,
    reason: str = "",
) -> WriteResult[MergeHistoryResult]:
    """Merge the source page's older revisions into the destination history.

    This is the documented safe subset of MediaWiki's ``Special:MergeHistory``.
    Revisions from the source page whose ``page_rev_number`` is at or below the
    cutoff are re-parented onto the destination page: their rows receive the
    destination's lowest revision numbers, the destination's existing revisions
    shift up, and the parent links are rebuilt across the combined chain. The
    destination's current revision and content are not changed.

    The subset has two constraints that keep the history coherent:

    * the cutoff must be older than the source's current revision, so the source
      keeps a current revision and can be soft-deleted through ``delete_page``;
    * every moved revision must be older than the destination's oldest revision,
      so the destination's current revision remains the newest point in its own
      history.

    ``base_revid`` is the destination's displayed current revision. The source is
    soft-deleted after its history moves, and one ``page.merge_history``
    operation-log row records the move.

    Raises:
        ContentValidationError: If the pages, cutoff or revision ordering are invalid.
        EditConflict: If ``base_revid`` is not the destination's current revision.
        PageNotFound: If either page does not exist.
        PermissionDenied: If the caller lacks delete rights on the source or edit
            rights on the destination, or either page is deleted, suppressed or
            has a suppressed current revision.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    if source_page_id == destination_page_id:
        raise ContentValidationError("Source and destination must be different pages")

    with transaction.atomic():
        locked = {
            page.pk: page
            for page in Page.objects.select_for_update()
            .filter(pk__in=[source_page_id, destination_page_id])
            .order_by("id")
        }
        source = locked.get(source_page_id)
        destination = locked.get(destination_page_id)
        if source is None:
            raise PageNotFound(details={"page_id": source_page_id})
        if destination is None:
            raise PageNotFound(details={"page_id": destination_page_id})

        require(author, "delete", source)
        require(author, "edit", destination)
        if source.is_deleted or destination.is_deleted:
            raise PermissionDenied("Cannot merge the history of a deleted page")
        if source.is_suppressed or destination.is_suppressed:
            raise PermissionDenied("Cannot merge the history of a suppressed page")
        if not can_reuse_current_content(author, source) or not can_reuse_current_content(
            author, destination
        ):
            raise PermissionDenied("Cannot merge a page with a suppressed current revision")

        destination_current = destination.current_revision
        if destination_current is None:
            raise EditConflict("The destination page has no current revision")
        if destination.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=destination)

        source_current = source.current_revision
        if source_current is None:
            raise ContentValidationError("The source page has no current revision")
        try:
            cutoff = Revision.objects.get(pk=cutoff_revid, page=source)
        except Revision.DoesNotExist as exc:
            raise ContentValidationError(
                "The cutoff revision does not belong to the source page"
            ) from exc
        if cutoff.page_rev_number >= source_current.page_rev_number:
            raise ContentValidationError(
                "The cutoff must be older than the source page's current revision"
            )

        selected = list(
            source.revisions.filter(page_rev_number__lte=cutoff.page_rev_number).order_by(
                "page_rev_number"
            )
        )
        if not selected:
            raise ContentValidationError("There are no source revisions to merge")

        destination_oldest = destination.revisions.order_by("page_rev_number").first()
        if destination_oldest is not None and not _revision_is_older(
            selected[-1], destination_oldest
        ):
            raise ContentValidationError(
                "Every merged revision must be older than the destination's oldest revision"
            )

        source_title = source.primary_title or ""
        destination_title = destination.primary_title or ""
        destination_originals = list(destination.revisions.order_by("page_rev_number"))
        moved_count = len(selected)

        # Park the moved rows on the destination with sentinel numbers so they do
        # not collide with any destination number or with each other.
        for offset, revision in enumerate(selected, start=1):
            revision.page = destination
            revision.page_rev_number = HISTORY_MERGE_TEMP_OFFSET + offset
            revision.save(update_fields=["page", "page_rev_number"])

        # Shift the destination's originals upward, highest first, so each target
        # number is free when the row is written.
        for revision in sorted(
            destination_originals, key=lambda item: item.page_rev_number, reverse=True
        ):
            revision.page_rev_number = revision.page_rev_number + moved_count
            revision.save(update_fields=["page_rev_number"])

        # Give the moved revisions the low numbers, oldest first.
        for revision_number, revision in enumerate(selected, start=1):
            revision.page_rev_number = revision_number
            revision.save(update_fields=["page_rev_number"])

        # Rebuild the parent chain across the merged history so ``diff=prev`` and
        # history consumers see one continuous sequence.
        previous: Revision | None = None
        for revision in destination.revisions.order_by("page_rev_number"):
            parent_id = previous.pk if previous is not None else None
            if revision.parent_revision_id != parent_id:
                revision.parent_revision_id = parent_id
                revision.save(update_fields=["parent_revision"])
            previous = revision

        # A restored source may have gaps from a previous merge. Use the
        # highest assigned number, not the number of rows, for the next edit.
        assert previous is not None  # Both histories were checked above.
        destination.revision_count = previous.page_rev_number
        destination.save(update_fields=["revision_count", "updated_at"])
        # The source keeps its ``revision_count`` (its last revision number), so a
        # later restore can still allocate a non-colliding number even though the
        # moved prefix left a gap.
        delete_page(
            page_id=source.pk,
            author=author,
            base_revid=source_current.pk,
            reason=reason or f"Merged history into {destination_title or destination.pk}",
        )

        emit_operation(
            "page.merge_history",
            target_type="page",
            target_id=destination.pk,
            actor=author,
            target_title=destination_title,
            reason=reason,
            details={
                "source_page_id": source.pk,
                "source_title": source_title,
                "revisions_moved": moved_count,
                "cutoff_revid": cutoff.pk,
                "source_deleted": True,
            },
        )
        return WriteResult(
            MergeHistoryResult(
                page=destination,
                source_page=source,
                revisions_moved=moved_count,
                cutoff_revision=cutoff,
            )
        )
