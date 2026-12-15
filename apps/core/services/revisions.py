"""Revision creation and state helpers."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence

from django.db import transaction
from django.utils import timezone

from common.hooks import HookVeto
from common.utils import actor_name
from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    EditConflict,
    HookVetoed,
    InvalidRevisionSlug,
    RevisionNotFound,
    RevisionStateError,
)
from apps.core.models.content import Content
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.slot import RevisionSlot
from apps.core.projections import sync_projections
from apps.core.services.content import get_or_create_content, validate_properties
from apps.core.services.events import (
    REVISION_CREATED,
    record_event,
    revision_created_payload,
)
from apps.core.services.hooks_helpers import (
    apply_revision_before_create,
    build_revision_draft,
    emit_revision_after_create,
)
from apps.core.services.patrol import author_is_autopatrolled
from apps.core.services.tags import apply_revision_tags
from apps.core.services.titles import sync_title_bindings
from apps.core.services.results import WriteResult

REQUIRED_SLOT_ROLES = frozenset({SlotRole.MAIN, SlotRole.PROPERTIES})


def validate_additional_slot_roles(additional_slots: Mapping[str, object]) -> None:
    """Reject invalid or reserved additional slot role names."""
    if not isinstance(additional_slots, Mapping):
        raise ContentValidationError("additional_slots must be an object")
    for role in additional_slots:
        if (
            not isinstance(role, str)
            or not role.strip()
            or len(role) > 32
            or role in REQUIRED_SLOT_ROLES
        ):
            raise ContentValidationError("Additional slot role names must be 1-32 characters")


def edit_conflict(*, base_revid: int | None, page: Page) -> EditConflict:
    """Build the standard conflict error for a stale ``base_revid`` on ``page``.

    Every write service raises this through one constructor so API payloads carry
    the same detail keys everywhere.
    """
    current = page.current_revision
    return EditConflict(
        details={
            "base_revid": base_revid,
            "current_revid": page.current_revision_id,
            "current_slug": current.slug if current else None,
        }
    )


def get_revision_state(revision: Revision) -> dict[str, Content]:
    """Return the ``role -> Content`` map for a revision.

    Raises:
        RevisionStateError: If a required slot is missing.
    """
    slots = {slot.role: slot.content for slot in revision.slots.select_related("content")}
    if not REQUIRED_SLOT_ROLES.issubset(slots):
        raise RevisionStateError(details={"revision_id": revision.pk, "roles": sorted(slots)})
    return slots


def _run_before_create_hook(
    *,
    page: Page,
    author,
    base_revid: int | None,
    main_content: Content,
    properties_content: Content,
    comment: str,
) -> tuple[Content, Content, str]:
    """Run ``revision.before_create`` and canonicalize any transformed slots.

    The draft starts from the caller's already-canonical ``Content`` rows, so an
    untouched edit reuses them. A listener may rewrite ``main``, ``properties``,
    ``comment`` or the main ``content_model``: changed values are re-canonicalized
    through :func:`~apps.core.services.content.get_or_create_content` and
    properties pass :func:`~apps.core.services.content.validate_properties`, which
    keeps a transformed draft under the same validation as an ordinary edit.

    Returns:
        The effective ``(main_content, properties_content, comment)`` triple.

    Raises:
        HookVetoed: If a listener vetoed the write.
        ContentValidationError: If a listener returned an invalid draft.
    """
    original_properties = copy.deepcopy(properties_content.as_json())
    draft = build_revision_draft(
        main=main_content.text,
        properties=copy.deepcopy(original_properties),
        comment=comment,
        content_model=main_content.content_model,
    )
    try:
        effective = apply_revision_before_create(
            draft,
            page_id=page.pk,
            actor=author,
            base_revid=base_revid,
        )
    except HookVeto as exc:
        raise HookVetoed(str(exc) or None) from exc

    raw_main = effective.get("main")
    raw_properties = effective.get("properties")
    raw_comment = effective.get("comment", "")
    raw_model = effective.get("content_model") or main_content.content_model
    if not isinstance(raw_main, str):
        raise ContentValidationError("revision.before_create must leave main as text")
    if not isinstance(raw_properties, dict):
        raise ContentValidationError("revision.before_create must leave properties as an object")
    if not isinstance(raw_comment, str):
        raise ContentValidationError("revision.before_create must leave comment as text")
    if not isinstance(raw_model, str) or not raw_model.strip():
        raise ContentValidationError("revision.before_create left an invalid content_model")

    if raw_model != main_content.content_model or raw_main != main_content.text:
        main_object, _ = get_or_create_content(raw_model, raw_main)
    else:
        main_object = main_content

    if raw_properties == original_properties:
        properties_object = properties_content
    else:
        validated_properties = validate_properties(copy.deepcopy(raw_properties))
        properties_object, _ = get_or_create_content(ContentModel.JSON, validated_properties)

    return main_object, properties_object, raw_comment


def _apply_redirect_target(page: Page, properties: dict) -> None:
    """Synchronize ``Page.redirect_target`` with the revision's redirect property."""
    redirect = properties.get("redirect")
    if not redirect:
        if page.redirect_target_id is not None:
            page.redirect_target = None
            page.save(update_fields=["redirect_target", "updated_at"])
        return

    target_id = redirect["target_page_id"]
    try:
        target = Page.objects.get(pk=target_id)
    except Page.DoesNotExist as exc:
        raise ContentValidationError("Redirect target does not exist") from exc
    if target.pk == page.pk:
        raise ContentValidationError("A page cannot redirect to itself")
    if page.redirect_target_id != target.pk:
        page.redirect_target = target
        page.save(update_fields=["redirect_target", "updated_at"])


def create_revision(
    *,
    page: Page,
    author,
    main_content: Content,
    properties_content: Content,
    comment: str = "",
    minor: bool = False,
    bot: bool = False,
    base_revid: int | None = None,
    ip: str | None = None,
    additional_slots: dict[str, Content] | None = None,
    tags: Sequence[str] | None = None,
) -> WriteResult[Revision]:
    """Create a complete revision and update the page's current pointer.

    The revision always has both ``main`` and ``properties`` slots and may carry
    additional named slots. Callers pass reusable ``Content`` objects; unchanged
    slots should reuse the current content. Optional ``tags`` are applied in the
    same transaction, so an unknown, inactive or unauthorised tag rolls the whole
    revision back.

    The ``revision.before_create`` filter runs after the page lock and base-revision
    check but before any row is written. A listener may transform the main text,
    properties or comment, or raise ``HookVeto`` to abort; the effective draft is
    still validated and permission-checked by the normal write path.
    ``revision.after_create`` fires after slots, the page pointer, tags and
    projections are durable.

    Raises:
        EditConflict: If ``base_revid`` does not match the page's current revision.
        ContentValidationError: If the properties content is not JSON or a listener
            returned an invalid draft.
        HookVetoed: If a ``revision.before_create`` listener vetoed the write.
        UnknownTag: If a tag name is not registered.
        InactiveTag: If a tag is inactive.
        PermissionDenied: If the author may not apply tags.
    """
    if properties_content.content_model != ContentModel.JSON:
        raise ContentValidationError("The properties slot must use the JSON content model")
    additional_slots = additional_slots if additional_slots is not None else {}
    validate_additional_slot_roles(additional_slots)
    if any(not isinstance(content, Content) for content in additional_slots.values()):
        raise ContentValidationError("Additional slot values must be Content objects")

    with transaction.atomic():
        page = Page.objects.select_for_update().get(pk=page.pk)

        if base_revid is not None and page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)

        main_content, properties_content, comment = _run_before_create_hook(
            page=page,
            author=author,
            base_revid=base_revid,
            main_content=main_content,
            properties_content=properties_content,
            comment=comment,
        )

        next_number = page.revision_count + 1
        parent = page.current_revision
        autopatrolled = author_is_autopatrolled(author)
        revision = Revision.objects.create(
            page=page,
            page_rev_number=next_number,
            parent_revision=parent,
            author=author,
            author_name=actor_name(author),
            author_ip=ip,
            comment=comment,
            minor=minor,
            bot=bot,
            patrolled=autopatrolled,
            patrolled_by=author if autopatrolled else None,
            patrolled_by_name=actor_name(author) if autopatrolled else "",
            patrolled_at=timezone.now() if autopatrolled else None,
        )
        RevisionSlot.objects.create(
            revision=revision,
            role=SlotRole.MAIN,
            content=main_content,
        )
        RevisionSlot.objects.create(
            revision=revision,
            role=SlotRole.PROPERTIES,
            content=properties_content,
        )
        for role, content in additional_slots.items():
            RevisionSlot.objects.create(
                revision=revision,
                role=role,
                content=content,
            )

        page.current_revision = revision
        page.revision_count = next_number
        page.save(update_fields=["current_revision", "revision_count", "updated_at"])

        applied_tags = apply_revision_tags(revision, tags, author)

        # All writers must project the final draft, including hook changes.
        properties = properties_content.as_json()
        _apply_redirect_target(page, properties)
        sync_title_bindings(
            page=page,
            revision=revision,
            properties=properties,
        )
        sync_projections(
            page=page,
            revision=revision,
            properties=properties,
        )

        titles = properties.get("titles")
        primary_title = ""
        if isinstance(titles, dict) and isinstance(titles.get("primary"), str):
            primary_title = titles["primary"]
        record_event(
            event_type=REVISION_CREATED,
            aggregate_type="revision",
            aggregate_id=revision.pk,
            data=revision_created_payload(
                page_id=page.pk,
                revision_id=revision.pk,
                page_rev_number=next_number,
                parent_revision_id=parent.pk if parent is not None else None,
                namespace=page.namespace,
                title=primary_title,
                main_sha1=main_content.sha1,
                properties_sha1=properties_content.sha1,
                actor=revision.author_name,
                comment=comment,
                minor=minor,
                bot=bot,
                tags=[tag.name for tag in applied_tags],
            ),
        )

        slot_texts = {
            SlotRole.MAIN.value: main_content.text,
            SlotRole.PROPERTIES.value: properties_content.text,
        }
        slot_texts.update({role: content.text for role, content in additional_slots.items()})
        emit_revision_after_create(
            page_id=page.pk,
            revision_id=revision.pk,
            revision_number=next_number,
            actor=author,
            summary=comment,
            content_model=main_content.content_model,
            slots=slot_texts,
        )

        return WriteResult(revision)


def resolve_revision(value) -> Revision:
    """Resolve a global revid or a ``p{page_id}-r{number}`` slug.

    Raises:
        InvalidRevisionSlug: If the value is neither an integer nor a valid slug.
        RevisionNotFound: If the revision does not exist.
    """
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        try:
            return Revision.objects.select_related("page").get(pk=int(value))
        except Revision.DoesNotExist as exc:
            raise RevisionNotFound(details={"revid": value}) from exc

    parsed = Revision.parse_slug(str(value))
    if parsed is None:
        raise InvalidRevisionSlug(details={"value": value})
    page_id, number = parsed
    try:
        return Revision.objects.select_related("page").get(
            page_id=page_id,
            page_rev_number=number,
        )
    except Revision.DoesNotExist as exc:
        raise RevisionNotFound(details={"value": value}) from exc
