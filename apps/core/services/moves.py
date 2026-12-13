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
from apps.core.services.pages import create_page, edit_page
from apps.core.services.rate_limits import check_rate_limit, rate_limits_exempt
from apps.core.services.results import WriteResult
from apps.core.services.tags import parse_tag_names
from apps.core.services.revisions import create_revision, edit_conflict, get_revision_state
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
        comment=reason,
        base_revid=moved.current_revision_id,
        tags=tags,
    ).value
    target_revision = create_revision(
        page=target,
        author=author,
        main_content=target_main,
        properties_content=target_props_content,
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
