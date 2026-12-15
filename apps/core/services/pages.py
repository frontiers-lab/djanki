"""Page lifecycle services: create, edit, delete, restore, suppress.

Protection lives in :mod:`apps.core.services.protection`; this module re-exports it
for backwards compatibility.
"""

from __future__ import annotations

from collections.abc import Sequence

from django.db import transaction
from django.utils import timezone

from apps.core.constants import (
    CODE_CONTENT_MODELS,
    MAIN_CONTENT_MODELS,
    TEXTUAL_CONTENT_MODELS,
    ContentModel,
)
from apps.core.exceptions import (
    ContentValidationError,
    HookVetoed,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    RevisionNotFound,
    RevisionStateError,
    TitleConflict,
)
from apps.core.models.content import Content
from apps.core.models.link_binding import ExternalLinkBinding, LinkBinding
from apps.core.hooks import dispatch_hook, emit_operation
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.namespaces import MEDIAWIKI
from apps.core.models.title_binding import TitleBinding
from apps.core.permissions import can_reuse_current_content, require
from apps.core.projections import enrich_properties, release_projections, sync_projections
from apps.core.services.blacklists import (
    check_content_allowed,
    check_property_titles_allowed,
    check_title_allowed,
)
from apps.core.services.content import (
    copy_properties,
    default_properties,
    get_or_create_content,
    get_or_create_main_content,
    validate_properties,
)
from apps.core.services.events import (
    PAGE_DELETED,
    PAGE_RESTORED,
    REVISION_DELETED,
    REVISION_RESTORED,
    page_lifecycle_payload,
    record_event,
    revision_visibility_payload,
)
from apps.core.services.hooks_helpers import (
    emit_page_before_delete,
    emit_page_before_restore,
)
from apps.core.services.protection import protect_page  # noqa: F401  (re-export)
from apps.core.services.rate_limits import check_rate_limit
from apps.core.services.results import WriteResult
from apps.core.services.signatures import expand_signatures
from apps.core.services.revisions import (
    REQUIRED_SLOT_ROLES,
    create_revision,
    edit_conflict,
    get_revision_state,
    validate_additional_slot_roles,
)
from apps.core.services.tags import parse_tag_names, validated_tag_names
from apps.core.services.titles import sync_title_bindings
from apps.core.titles import normalize_title
from common.hooks import HookVeto

# Content models rendered as prose. Code and JSON main slots are editable but are
# never parsed or rendered as wikitext; they keep their model for the page's life.
TEXTUAL_MAIN_MODELS = TEXTUAL_CONTENT_MODELS


def _validate_main_model(content_model: str) -> None:
    """Reject a main-slot content model outside the supported set.

    Raises:
        ContentValidationError: If the model is not one of ``MAIN_CONTENT_MODELS``.
    """
    if content_model not in MAIN_CONTENT_MODELS:
        allowed = ", ".join(str(model) for model in MAIN_CONTENT_MODELS)
        raise ContentValidationError(
            f"Unsupported main content model '{content_model}'; expected one of {allowed}"
        )


def _require_code_model_right(author, content_model: str) -> None:
    """Require ``core.edit_content_model`` when a new page selects a code model.

    Markdown, wikitext and text keep the existing MediaWiki-compatible behaviour;
    CSS, JavaScript and JSON follow MediaWiki's ``editcontentmodel`` right.
    """
    if content_model in CODE_CONTENT_MODELS:
        require(author, "edit_content_model")


def _check_main_content(content_model: str, text: str) -> None:
    """Run the spam check for prose slots and skip it for code-like content."""
    if content_model in TEXTUAL_MAIN_MODELS:
        check_content_allowed(text)


def _enrichment_text(content_model: str, text: str) -> str:
    """Return text for template tracking; code slots are never parsed as wikitext."""
    return text if content_model in TEXTUAL_MAIN_MODELS else ""


def _additional_slot_contents(
    slot_values: dict[str, tuple[str, object]],
) -> dict[str, Content]:
    """Canonicalize additional slot inputs into reusable content rows."""
    validate_additional_slot_roles(slot_values)
    content_by_role: dict[str, Content] = {}
    for role, slot in slot_values.items():
        if not isinstance(slot, (tuple, list)) or len(slot) != 2:
            raise ContentValidationError(
                "Each additional slot must contain a content model and content value"
            )
        content_model, value = slot
        if not isinstance(content_model, str):
            raise ContentValidationError("Additional slot content_model must be a string")
        content_by_role[role], _ = get_or_create_content(content_model, value)
    return content_by_role


def _validate_title_set(properties: dict, namespace: int) -> str:
    """Validate that all titles are in the expected namespace and return the primary key."""
    primary = normalize_title(properties["titles"]["primary"], namespace)
    if primary.namespace != namespace:
        raise InvalidTitle("The primary title must be in the page namespace")
    for alias in properties["titles"].get("aliases", []):
        alias_norm = normalize_title(alias, namespace)
        if alias_norm.namespace != namespace:
            raise InvalidTitle("Aliases must be in the page namespace")
    return primary.key


def _raise_if_title_conflict(properties: dict, namespace: int) -> None:
    """Fail fast when any desired title is active on another page."""
    keys = [normalize_title(properties["titles"]["primary"], namespace).key]
    keys.extend(
        normalize_title(alias, namespace).key for alias in properties["titles"].get("aliases", [])
    )
    conflict = (
        TitleBinding.objects.filter(
            namespace=namespace,
            normalized_title__in=keys,
            released_at__isnull=True,
        )
        .select_related("page")
        .first()
    )
    if conflict is not None:
        raise TitleConflict(
            details={
                "namespace": namespace,
                "title": conflict.display_title,
                "conflicting_page_id": conflict.page_id,
            }
        )


def create_page(
    *,
    title: str,
    main_content: str,
    author,
    content_model: str = ContentModel.MARKDOWN,
    properties: dict | None = None,
    namespace: int = 0,
    comment: str = "",
    ip: str | None = None,
    request_ip: str | None = None,
    additional_slots: dict[str, tuple[str, object]] | None = None,
    tags: Sequence[str] | None = None,
) -> WriteResult[Page]:
    """Create a page and its first revision atomically.

    ``properties`` defaults to a standard object containing ``title`` as the primary
    title. If supplied, its primary title must normalize to the same key as ``title``.
    ``additional_slots`` maps role names to ``(content_model, value)`` pairs. Optional
    ``tags`` are applied to the first revision in the same transaction. ``request_ip``
    keys the ``edit`` rate limit for anonymous callers without changing the stored
    revision attribution (``ip``).
    """
    normalized = normalize_title(title, namespace)
    # Pass the intended title so a blocked user with an ``allow_usertalk`` block can
    # create their own User talk: page even though no Page row exists yet.
    require(
        author,
        "edit",
        title=normalized.display,
        namespace=normalized.namespace,
        title_key=normalized.key,
    )

    if normalized.namespace == MEDIAWIKI:
        # New interface pages are code-like content even before a Page row exists,
        # so the object-level check in ``can()`` cannot fire for this path.
        require(author, "edit_interface")
    check_rate_limit("edit", author, request_ip=request_ip or ip)
    check_title_allowed(normalized)
    if properties is None:
        properties = default_properties(normalized.display)
    else:
        properties = copy_properties(properties)
        validate_properties(properties)

    properties_primary = normalize_title(
        properties["titles"]["primary"],
        normalized.namespace,
    )
    if properties_primary.key != normalized.key:
        raise InvalidTitle("The properties primary title does not match the page title")
    _validate_title_set(properties, normalized.namespace)
    check_property_titles_allowed(properties, normalized.namespace)
    _raise_if_title_conflict(properties, normalized.namespace)

    _validate_main_model(content_model)
    _require_code_model_right(author, content_model)
    if content_model in TEXTUAL_MAIN_MODELS:
        main_content = expand_signatures(main_content, author)
    _check_main_content(content_model, main_content)

    with transaction.atomic():
        page = Page.objects.create(namespace=normalized.namespace)
        properties = enrich_properties(
            page=page,
            author=author,
            properties=properties,
            main_text=_enrichment_text(content_model, main_content),
        )
        main_object, _ = get_or_create_main_content(content_model, main_content)
        properties_object, _ = get_or_create_content(ContentModel.JSON, properties)
        additional_content = _additional_slot_contents(
            additional_slots if additional_slots is not None else {}
        )
        create_revision(
            page=page,
            author=author,
            main_content=main_object,
            properties_content=properties_object,
            comment=comment,
            ip=ip,
            additional_slots=additional_content,
            tags=tags,
        )
        page.refresh_from_db()
        emit_operation(
            "page.created",
            target_type="page",
            target_id=page.pk,
            actor=author,
            target_title=page.primary_title or title,
            reason=comment,
            details={"revision_id": page.current_revision_id, "tags": parse_tag_names(tags)},
        )
        return WriteResult(page)


def edit_page(
    *,
    page_id: int,
    author,
    base_revid: int,
    main: str | None = None,
    content_model: str | None = None,
    properties: dict | None = None,
    comment: str = "",
    minor: bool = False,
    bot: bool = False,
    ip: str | None = None,
    request_ip: str | None = None,
    additional_slots: dict[str, tuple[str, object]] | None = None,
    remove_slots: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
) -> WriteResult[Revision]:
    """Create a new revision for an existing page.

    ``base_revid`` is mandatory. At least one slot must be supplied; unchanged slots,
    including additional slots, reuse their current content. Optional ``tags`` are
    applied in the same transaction and abort the edit when invalid. ``request_ip``
    keys the ``edit`` rate limit for anonymous callers.

    ``remove_slots`` drops named additional slots from the new revision; the
    required ``main``/``properties`` roles can never be removed.
    ``content_model`` is optional and exists only so a client that tries to change
    the main slot's model can be rejected with a clear validation error. A page's
    main model is fixed at creation; the existing model is always used for parsing,
    rendering and storage.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    if main is None and properties is None and not additional_slots and not remove_slots:
        raise ContentValidationError("An edit must change at least one slot")
    removed_roles = list(dict.fromkeys(remove_slots or ()))
    if set(removed_roles) & REQUIRED_SLOT_ROLES:
        raise ContentValidationError("The main and properties slots cannot be removed")
    if set(removed_roles) & set(additional_slots or {}):
        raise ContentValidationError("A slot cannot be both edited and removed")

    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc

        require(author, "edit", page)
        check_rate_limit("edit", author, request_ip=request_ip or ip)
        if page.is_deleted or page.is_suppressed:
            raise PermissionDenied("Cannot edit a deleted or suppressed page")
        if not can_reuse_current_content(author, page):
            raise PermissionDenied("Cannot edit a page whose current revision is suppressed")
        if page.current_revision_id is None:
            raise RevisionStateError("The page has no current revision")
        if page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)

        current_revision = page.current_revision
        if current_revision is None:
            raise RevisionStateError("The page has no current revision")
        state = get_revision_state(current_revision)
        current_main = state["main"]
        current_properties = state["properties"]
        extra_content = {
            role: content for role, content in state.items() if role not in REQUIRED_SLOT_ROLES
        }
        extra_content.update(
            _additional_slot_contents(additional_slots if additional_slots is not None else {})
        )
        for role in removed_roles:
            extra_content.pop(role, None)

        if content_model is not None and content_model != current_main.content_model:
            raise ContentValidationError(
                "The main slot content model cannot be changed: this page is "
                f"'{current_main.content_model}', not '{content_model}'"
            )

        if main is None:
            main_object = current_main
        else:
            if current_main.content_model in TEXTUAL_MAIN_MODELS:
                main = expand_signatures(main, author)
            _check_main_content(current_main.content_model, main)
            main_object, _ = get_or_create_main_content(current_main.content_model, main)

        if properties is not None:
            properties = copy_properties(properties)
            validate_properties(properties)
            check_property_titles_allowed(properties, page.namespace)
        if main is not None:
            # Recompute server-managed properties (tracking categories) whenever the
            # main text changes, even if the editor only submitted the text slot.
            base_properties = (
                properties
                if properties is not None
                else copy_properties(current_properties.as_json())
            )
            properties = enrich_properties(
                page=page,
                author=author,
                properties=base_properties,
                main_text=_enrichment_text(current_main.content_model, main),
            )
            properties_object, _ = get_or_create_content(ContentModel.JSON, properties)
        elif properties is not None:
            # A properties-only edit keeps the server-managed tracking keys; the
            # client payload had them stripped by validate_properties.
            current_tracking = current_properties.as_json().get("tracking_categories")
            if isinstance(current_tracking, list) and current_tracking:
                properties["tracking_categories"] = current_tracking
            properties_object, _ = get_or_create_content(ContentModel.JSON, properties)
        else:
            properties_object = current_properties

        revision = create_revision(
            page=page,
            author=author,
            main_content=main_object,
            properties_content=properties_object,
            comment=comment,
            minor=minor,
            bot=bot,
            base_revid=base_revid,
            ip=ip,
            additional_slots=extra_content,
            tags=tags,
        ).value
        emit_operation(
            "page.edited",
            target_type="page",
            target_id=page.pk,
            actor=author,
            target_title=page.primary_title or "",
            reason=comment,
            details={
                "revision_id": revision.pk,
                "revision_number": revision.page_rev_number,
                "tags": parse_tag_names(tags),
            },
        )
        return WriteResult(revision)


def _release_active_projections(page: Page, revision) -> None:
    """Release active title, category, file-usage and link bindings for a page."""
    now = timezone.now()
    page.title_bindings.filter(released_at__isnull=True).update(
        released_at=now,
        released_revision=revision,
    )
    page.category_bindings.filter(released_at__isnull=True).update(
        released_at=now,
        released_revision=revision,
    )
    page.file_usage_bindings.filter(released_at__isnull=True).update(
        released_at=now,
        released_revision=revision,
    )
    LinkBinding.objects.filter(source_page=page, released_at__isnull=True).update(
        released_at=now,
        released_revision=revision,
    )
    ExternalLinkBinding.objects.filter(source_page=page, released_at__isnull=True).update(
        released_at=now,
        released_revision=revision,
    )
    release_projections(page=page, revision=revision)


def delete_page(
    *,
    page_id: int,
    author,
    base_revid: int,
    reason: str = "",
    tags: Sequence[str] | None = None,
) -> WriteResult[None]:
    """Soft-delete a page and release its titles.

    The operation writes no revision, so ``tags`` are recorded on the operation-log
    details for parity with the MediaWiki delete log.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc
        require(author, "delete", page)
        if page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)
        tag_names = validated_tag_names(tags, actor=author)
        if not page.is_deleted:
            target_title = page.primary_title or ""
            try:
                emit_page_before_delete(
                    page_id=page.pk,
                    actor=author,
                    reason=reason,
                    base_revid=base_revid,
                    revision_id=page.current_revision_id,
                )
            except HookVeto as exc:
                raise HookVetoed(str(exc) or None) from exc
            _release_active_projections(page, page.current_revision)
            page.is_deleted = True
            page.save(update_fields=["is_deleted", "updated_at"])
            emit_operation(
                "page.deleted",
                target_type="page",
                target_id=page.pk,
                actor=author,
                target_title=target_title,
                reason=reason,
                details={
                    "revision_id": page.current_revision_id,
                    "tags": tag_names,
                },
            )
            record_event(
                event_type=PAGE_DELETED,
                aggregate_type="page",
                aggregate_id=page.pk,
                data=page_lifecycle_payload(page_id=page.pk),
            )
    return WriteResult(None)


def restore_page(
    *,
    page_id: int,
    author,
    base_revid: int,
    reason: str = "",
    tags: Sequence[str] | None = None,
) -> WriteResult[Page]:
    """Restore a soft-deleted page and rebuild its projections.

    The operation writes no revision, so ``tags`` are recorded on the operation-log
    details for parity with the MediaWiki undelete log.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc
        require(author, "restore", page)
        if page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)
        tag_names = validated_tag_names(tags, actor=author)
        current_revision = page.current_revision
        if current_revision is None:
            raise RevisionStateError("The page has no current revision")
        state = get_revision_state(current_revision)
        properties = state["properties"].as_json()
        try:
            emit_page_before_restore(
                page_id=page.pk,
                actor=author,
                reason=reason,
                base_revid=base_revid,
                revision_id=current_revision.pk,
            )
        except HookVeto as exc:
            raise HookVetoed(str(exc) or None) from exc
        sync_title_bindings(
            page=page,
            revision=current_revision,
            properties=properties,
        )
        sync_projections(
            page=page,
            revision=current_revision,
            properties=properties,
        )
        page.is_deleted = False
        page.save(update_fields=["is_deleted", "updated_at"])
        record_event(
            event_type=PAGE_RESTORED,
            aggregate_type="page",
            aggregate_id=page.pk,
            data=page_lifecycle_payload(page_id=page.pk),
        )
        emit_operation(
            "page.restored",
            target_type="page",
            target_id=page.pk,
            actor=author,
            target_title=page.primary_title or "",
            reason=reason,
            details={"revision_id": current_revision.pk, "tags": tag_names},
        )
        return WriteResult(page)


def suppress_revision(
    *,
    revision_id: int,
    author,
    suppressed: bool = True,
    base_revid: int | None = None,
    reason: str = "",
) -> WriteResult[None]:
    """Set or clear the suppression flag on a revision.

    ``base_revid`` is optional for service compatibility but every browser and
    REST caller passes the page's current revision id. When supplied, a newer
    current revision raises the standard :class:`EditConflict`, so a concurrent
    edit cannot be overlooked while visibility is being changed. ``reason`` is
    carried on the revision visibility event for audit consumers.
    """
    from apps.core.models.revision import Revision

    with transaction.atomic():
        try:
            revision = (
                Revision.objects.select_for_update().select_related("page").get(pk=revision_id)
            )
        except Revision.DoesNotExist as exc:
            raise RevisionNotFound(details={"revision_id": revision_id}) from exc
        require(author, "suppress", revision.page)
        if base_revid is not None and revision.page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=revision.page)
        revision.suppressed = suppressed
        revision.save(update_fields=["suppressed"])
        page = revision.page
        if page.current_revision_id == revision.pk and not page.is_deleted:
            # Visibility of the current revision feeds every content projection;
            # resync now so suppressed text disappears from search and interface
            # messages (and comes back when the revision is restored).
            properties = get_revision_state(revision)["properties"].as_json()
            sync_projections(page=page, revision=revision, properties=properties)
        emit_operation(
            "revision.suppressed" if suppressed else "revision.unsuppressed",
            target_type="revision",
            target_id=revision.pk,
            actor=author,
            target_title=page.primary_title or "",
            reason=reason,
            details={"page_id": page.pk, "suppressed": suppressed},
        )
        record_event(
            event_type=REVISION_DELETED if suppressed else REVISION_RESTORED,
            aggregate_type="revision",
            aggregate_id=revision.pk,
            data=revision_visibility_payload(
                page_id=revision.page_id,
                revision_id=revision.pk,
                suppressed=suppressed,
                reason=reason,
            ),
        )
    return WriteResult(None)


def suppress_page(
    *,
    page_id: int,
    author,
    suppressed: bool = True,
    base_revid: int | None = None,
    reason: str = "",
) -> WriteResult[Page]:
    """Set or clear page-level suppression (issue #27).

    Requires ``core.suppress_page``. A suppressed page is unreadable to
    everyone without that right (see ``apps.core.permissions``) and its
    projections are resynced so search/interface rows drop it; clearing the
    flag resyncs them back. ``base_revid``, when supplied, must still be the
    page's current revision.
    """
    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc
        require(author, "suppress", page)
        if base_revid is not None and page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)
        if page.is_suppressed != bool(suppressed):
            page.is_suppressed = bool(suppressed)
            page.save(update_fields=["is_suppressed", "updated_at"])
            revision = page.current_revision
            if revision is not None and not page.is_deleted:
                properties = get_revision_state(revision)["properties"].as_json()
                sync_projections(page=page, revision=revision, properties=properties)
            dispatch_hook(
                "operation",
                event="page.suppressed" if suppressed else "page.unsuppressed",
                target_type="page",
                target_id=page.pk,
                actor=author,
                target_title=page.primary_title or "",
                reason=reason,
                details={"revision_id": page.current_revision_id},
            )
    page.refresh_from_db()
    return WriteResult(page)


def set_revision_deleted(
    *,
    revision_id: int,
    author,
    deleted: bool = True,
    base_revid: int | None = None,
    reason: str = "",
) -> WriteResult[None]:
    """Set or clear a revision's ``deleted`` visibility flag (issue #27).

    This is the MediaWiki revision-delete level below suppression: it
    requires ``core.delete_page`` rather than ``core.suppress_page``.
    Deleted revisions are hidden from ordinary history/export readers.
    When the current revision changes state its projections resync, and a
    visibility outbox event is recorded for downstream consumers.
    """
    with transaction.atomic():
        try:
            revision = (
                Revision.objects.select_for_update().select_related("page").get(pk=revision_id)
            )
        except Revision.DoesNotExist as exc:
            raise RevisionNotFound(details={"revision_id": revision_id}) from exc
        require(author, "delete", revision.page)
        if base_revid is not None and revision.page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=revision.page)
        if revision.deleted != bool(deleted):
            revision.deleted = bool(deleted)
            revision.save(update_fields=["deleted"])
            page = revision.page
            if page.current_revision_id == revision.pk and not page.is_deleted:
                properties = get_revision_state(revision)["properties"].as_json()
                sync_projections(page=page, revision=revision, properties=properties)
            dispatch_hook(
                "operation",
                event="revision.deleted" if deleted else "revision.undeleted",
                target_type="revision",
                target_id=revision.pk,
                actor=author,
                target_title=page.primary_title or "",
                reason=reason,
                details={"page_id": page.pk},
            )
            record_event(
                event_type=REVISION_DELETED if deleted else REVISION_RESTORED,
                aggregate_type="revision",
                aggregate_id=revision.pk,
                data=revision_visibility_payload(
                    page_id=revision.page_id,
                    revision_id=revision.pk,
                    suppressed=revision.suppressed,
                    reason=reason,
                ),
            )
    return WriteResult(None)
