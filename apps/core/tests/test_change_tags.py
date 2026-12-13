"""Change tag registry, application and write-path integration tests."""

import json

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.core.exceptions import InactiveTag, PermissionDenied, UnknownTag
from apps.core.models.outbox import OutboxEvent
from apps.core.models.revision import Revision
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.protection import protect_page
from apps.core.services.tags import (
    BUILTIN_CHANGE_TAGS,
    apply_revision_tags,
    define_change_tag,
    remove_revision_tags,
    resolve_tags,
    revision_tag_names,
    seed_builtin_change_tags,
    set_change_tag_active,
)
from apps.file.services.files import upload_file
from apps.special.models import OperationLog
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_builtin_tags_exist_and_seed_is_idempotent():
    """Fresh migrations seed the built-ins; rerunning adds nothing."""
    names = set(ChangeTag.objects.values_list("name", flat=True))
    assert set(BUILTIN_CHANGE_TAGS).issubset(names)

    result = seed_builtin_change_tags()
    assert result == {"created": 0, "total": len(BUILTIN_CHANGE_TAGS)}
    assert set(ChangeTag.objects.values_list("name", flat=True)) == names


def test_resolve_tags_preserves_order_and_rejects_unknown_and_inactive(user):
    """Resolution deduplicates input, keeps order and enforces active state."""
    define_change_tag(name="test-live", actor=user)
    define_change_tag(name="test-off", actor=user)
    set_change_tag_active(name="test-off", active=False, actor=user)

    resolved = resolve_tags(["test-live", "test-live"], actor=user)
    assert [tag.name for tag in resolved] == ["test-live"]

    with pytest.raises(UnknownTag) as missing:
        resolve_tags(["not-registered"], actor=user)
    assert missing.value.details["tags"] == ["not-registered"]

    with pytest.raises(InactiveTag) as inactive:
        resolve_tags(["test-off"], actor=user)
    assert inactive.value.details["tags"] == ["test-off"]

    # Read-path resolution may still see the inactive tag.
    assert [tag.name for tag in resolve_tags(["test-off"], actor=user, for_apply=False)] == [
        "test-off"
    ]


def test_define_and_deactivate_require_manage_permission(user, plain_user):
    """Only holders of core.manage_change_tags may define or toggle tags."""
    with pytest.raises(PermissionDenied):
        define_change_tag(name="test-denied", actor=plain_user)
    tag = define_change_tag(name="test-managed", display_name="Managed", actor=user)
    assert tag.defined_by == user
    assert tag.display_name == "Managed"

    with pytest.raises(PermissionDenied):
        set_change_tag_active(name="test-managed", active=False, actor=plain_user)
    assert set_change_tag_active(name="test-managed", active=False, actor=user).active is False


def test_create_page_applies_tags_and_records_them_in_the_event(user):
    """A tagged create writes RevisionTag rows and an additive event field."""
    page = create_page(
        title="Tagged Create",
        main_content="body",
        author=user,
        tags=["rollback", "mw-undo"],
    ).value
    revision = page.current_revision
    assert revision is not None
    assert revision_tag_names(revision) == ["rollback", "mw-undo"]

    event = OutboxEvent.objects.get(event_type="revision.created")
    payload = json.loads(event.payload)
    assert payload["tags"] == ["rollback", "mw-undo"]


def test_edit_applies_tags_and_rolls_back_unknown_tag(user):
    """An invalid tag aborts the edit instead of leaving a partial revision."""
    page = create_page(title="Tagged Edit", main_content="one", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None

    updated = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first_revid,
        main="two",
        tags=["mw-replace"],
    ).value
    assert revision_tag_names(updated) == ["mw-replace"]

    revision_count = Revision.objects.filter(page=page).count()
    with pytest.raises(UnknownTag):
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=updated.pk,
            main="three",
            tags=["does-not-exist"],
        )
    assert Revision.objects.filter(page=page).count() == revision_count
    page.refresh_from_db()
    assert page.current_revision_id == updated.pk


def test_inactive_tag_aborts_create_and_leaves_no_page(user):
    """The whole create transaction rolls back when a tag is inactive."""
    define_change_tag(name="test-paused", actor=user)
    set_change_tag_active(name="test-paused", active=False, actor=user)
    before = OutboxEvent.objects.filter(event_type="revision.created").count()

    with pytest.raises(InactiveTag):
        create_page(
            title="Inactive Tag Page",
            main_content="body",
            author=user,
            tags=["test-paused"],
        )
    from apps.core.models.page import Page

    assert not Page.objects.filter(title_bindings__display_title="Inactive Tag Page").exists()
    assert OutboxEvent.objects.filter(event_type="revision.created").count() == before


def test_apply_requires_apply_change_tags(user, plain_user):
    """A user without core.apply_change_tags cannot tag an edit."""
    page = create_page(title="Apply Permission", main_content="body", author=user).value
    plain_user.groups.add(Group.objects.get(name="user"))
    assert plain_user.has_perm("core.apply_change_tags") is True

    no_group_user = make_user(username="no-group")
    base_revid = page.current_revision_id
    assert base_revid is not None
    with pytest.raises(PermissionDenied):
        edit_page(
            page_id=page.pk,
            author=no_group_user,
            base_revid=base_revid,
            main="changed",
            tags=["rollback"],
        )


def test_apply_and_remove_revision_tags_are_idempotent(user):
    """Repeated application and removal do not duplicate or fail."""
    page = create_page(title="Idempotent Tags", main_content="body", author=user).value
    revision = page.current_revision
    assert revision is not None

    apply_revision_tags(revision, ["rollback"], user)
    apply_revision_tags(revision, ["rollback"], user)
    assert RevisionTag.objects.filter(revision=revision, tag__name="rollback").count() == 1

    remove_revision_tags(revision, ["rollback"], user)
    remove_revision_tags(revision, ["rollback"], user)
    assert revision_tag_names(revision) == []


def test_delete_restore_and_protect_record_tags_in_operation_details(user):
    """Operations without a revision still validate and log their tags."""
    page = create_page(title="Lifecycle Tags", main_content="body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "autoconfirmed"},
        base_revid=base_revid,
        tags=["rollback"],
    )
    delete_page(page_id=page.pk, author=user, base_revid=base_revid, tags=["mw-blank"])
    restore_page(page_id=page.pk, author=user, base_revid=base_revid, tags=["mw-undo"])

    assert OperationLog.objects.get(event="page.protected").details["tags"] == ["rollback"]
    assert OperationLog.objects.get(event="page.deleted").details["tags"] == ["mw-blank"]
    assert OperationLog.objects.get(event="page.restored").details["tags"] == ["mw-undo"]


def test_upload_records_tags_in_operation_details(user, settings, tmp_path):
    """File uploads write no revision, so tags land on the upload log details."""
    settings.MEDIA_ROOT = tmp_path
    upload_file(
        uploaded_file=SimpleUploadedFile("Tagged.txt", b"content"),
        author=user,
        tags=["rollback"],
    )
    assert OperationLog.objects.get(event="file.uploaded").details["tags"] == ["rollback"]


def test_operation_tags_reject_unknown_before_writing(user):
    """A delete with an unknown tag leaves the page live."""
    page = create_page(title="Delete Rollback", main_content="body", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    with pytest.raises(UnknownTag):
        delete_page(
            page_id=page.pk,
            author=user,
            base_revid=base_revid,
            tags=["not-registered"],
        )
    page.refresh_from_db()
    assert page.is_deleted is False
