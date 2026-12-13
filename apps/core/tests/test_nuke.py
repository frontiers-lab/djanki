"""Tests for Nuke-style prefix mass deletion (ADR 0043)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from apps.core.exceptions import HookVetoed, PermissionDenied
from apps.core.services import nuke
from apps.core.services.nuke import (
    MAX_NUKE_LIMIT,
    SKIP_PROTECTED,
    SKIP_SUPPRESSED,
    nuke_delete,
    nuke_preview,
)
from apps.core.services.pages import delete_page, protect_page, suppress_revision
from apps.special.models import OperationLog
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
User = get_user_model()


def _delete_only(username: str = "nuke-deleter"):
    """Return a user who may delete pages but is not a sysop."""
    account = make_user(username=username)
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="delete_page")
    )
    # Refetch so Django's permission cache is built from the new grant.
    return User.objects.get(pk=account.pk)


def test_preview_matches_prefix_case_insensitively_and_filters_namespace(user):
    """Matching is case-folded, primary-only and limited to one namespace."""
    alpha = make_page(title="Nuke Alpha", author=user)
    beta = make_page(title="nuke beta", author=user)
    make_page(title="Nuke Gamma", namespace=1, author=user)
    make_page(title="Other Alpha", author=user)

    preview = nuke_preview(pattern="NUKE", namespace=0, performer=user)

    titles = [item.title for item in preview.items]
    assert "Nuke Alpha" in titles
    assert "Nuke beta" in titles
    assert "Nuke Gamma" not in titles
    assert "Other Alpha" not in titles
    # Newest pages first.
    assert [item.page_id for item in preview.items] == sorted(
        [item.page_id for item in preview.items], reverse=True
    )
    assert alpha.pk in {item.page_id for item in preview.items}
    assert beta.pk in {item.page_id for item in preview.items}
    assert preview.truncated is False


def test_preview_limit_is_bounded_and_truncation_is_reported(user):
    """The limit is clamped to 1..500 and more matches set ``truncated``."""
    for index in range(4):
        make_page(title=f"Nuke Limit {index}", author=user)

    bounded = nuke_preview(pattern="Nuke Limit", namespace=0, limit=2, performer=user)
    assert len(bounded.items) == 2
    assert bounded.limit == 2
    assert bounded.truncated is True

    clamped_high = nuke_preview(pattern="Nuke Limit", namespace=0, limit=9999, performer=user)
    assert clamped_high.limit == MAX_NUKE_LIMIT
    assert clamped_high.truncated is False

    clamped_low = nuke_preview(pattern="Nuke Limit", namespace=0, limit=0, performer=user)
    assert clamped_low.limit == 1
    assert len(clamped_low.items) == 1

    defaulted = nuke_preview(pattern="Nuke Limit", namespace=0, performer=user)
    assert defaulted.limit == 100


def test_preview_does_not_delete_anything(user):
    """A preview leaves every matched page untouched."""
    page = make_page(title="Nuke Preview Only", author=user)

    nuke_preview(pattern="Nuke Preview", namespace=0, performer=user)

    page.refresh_from_db()
    assert page.is_deleted is False
    assert OperationLog.objects.filter(event="page.deleted").count() == 0


def test_permission_denial_happens_up_front(plain_user):
    """A caller without core.delete_page cannot preview or delete."""
    make_page(title="Nuke Denied", author=make_user(username="nuke-author", superuser=True))

    with pytest.raises(PermissionDenied):
        nuke_preview(pattern="Nuke", namespace=0, performer=plain_user)
    with pytest.raises(PermissionDenied):
        nuke_delete(pattern="Nuke", namespace=0, performer=plain_user)
    assert OperationLog.objects.filter(event="page.deleted").count() == 0


def test_protected_and_suppressed_pages_are_skipped(user):
    """Edit protection above the performer and suppression are reported, not deleted."""
    deleter = _delete_only()
    protected = make_page(title="Nuke Protected", author=user)
    protected_revid = protected.current_revision_id
    assert protected_revid is not None
    protect_page(
        page_id=protected.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=protected_revid,
    )

    suppressed = make_page(title="Nuke Suppressed", author=user)
    suppressed_revid = suppressed.current_revision_id
    assert suppressed_revid is not None
    suppress_revision(revision_id=suppressed_revid, author=user, suppressed=True)

    preview = nuke_preview(pattern="Nuke", namespace=0, performer=deleter)
    reasons = {item.title: item.skip_reason for item in preview.items}
    assert reasons["Nuke Protected"] == SKIP_PROTECTED
    assert reasons["Nuke Suppressed"] == SKIP_SUPPRESSED
    assert preview.deletable_count == 0

    result = nuke_delete(pattern="Nuke", namespace=0, performer=deleter)
    assert result.deleted_count == 0
    protected.refresh_from_db()
    suppressed.refresh_from_db()
    assert protected.is_deleted is False
    assert suppressed.is_deleted is False
    assert OperationLog.objects.filter(event="page.deleted").count() == 0


def test_delete_removes_matches_and_writes_operation_logs(user):
    """Each page logs ``page.deleted`` and the batch logs one ``page.nuked`` summary."""
    first = make_page(title="Nuke Batch One", author=user)
    second = make_page(title="Nuke Batch Two", author=user)

    result = nuke_delete(
        pattern="Nuke Batch",
        namespace=0,
        performer=user,
        reason="mass cleanup",
    )

    assert result.deleted_count == 2
    assert result.failed_count == 0
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is True

    delete_rows = OperationLog.objects.filter(event="page.deleted")
    assert delete_rows.count() == 2
    assert {row.reason for row in delete_rows} == {"mass cleanup"}

    summary = OperationLog.objects.get(event="page.nuked")
    assert summary.target_type == "batch"
    assert summary.details["deleted"] == 2
    assert summary.details["matched"] == 2
    assert summary.details["namespace"] == 0


def test_partial_failure_does_not_roll_back_earlier_deletes(user, monkeypatch):
    """One page's failure is reported while already-deleted pages stay deleted."""
    first = make_page(title="Nuke Failure A", author=user)
    second = make_page(title="Nuke Failure B", author=user)
    real_delete = nuke.delete_page

    def flaky_delete(*, page_id: int, **kwargs):
        """Fail for the first page and delegate everything else."""
        if page_id == first.pk:
            raise HookVetoed("a hook vetoed this page")
        return real_delete(page_id=page_id, **kwargs)

    monkeypatch.setattr(nuke, "delete_page", flaky_delete)

    result = nuke_delete(pattern="Nuke Failure", namespace=0, performer=user)

    assert result.deleted_count == 1
    assert result.failed_count == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is False
    assert second.is_deleted is True
    summary = OperationLog.objects.get(event="page.nuked")
    assert summary.details["deleted"] == 1
    assert summary.details["failed"] == 1


def test_page_ids_narrow_the_selection(user):
    """An explicit selection deletes only those previewed pages."""
    first = make_page(title="Nuke Select One", author=user)
    second = make_page(title="Nuke Select Two", author=user)

    result = nuke_delete(
        pattern="Nuke Select",
        namespace=0,
        performer=user,
        page_ids=[first.pk],
    )

    assert result.deleted_count == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is False

    empty = nuke_delete(
        pattern="Nuke Select",
        namespace=0,
        performer=user,
        page_ids=[],
    )
    assert empty.deleted_count == 0
    second.refresh_from_db()
    assert second.is_deleted is False


def test_deleted_pages_no_longer_match(user):
    """Deleting a page releases its active title, so it drops out of later matches."""
    page = make_page(title="Nuke Gone", author=user)
    revid = page.current_revision_id
    assert revid is not None
    delete_page(page_id=page.pk, author=user, base_revid=revid)

    preview = nuke_preview(pattern="Nuke Gone", namespace=0, performer=user)

    assert preview.items == ()
