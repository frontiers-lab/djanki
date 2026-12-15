"""Tests for the shared recent-changes row model and merge."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import AnonymousUser, Group
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, delete_page
from apps.special.models import OperationLog
from apps.special.services.recent_changes import (
    LOG_KIND,
    REVISION_KIND,
    RecentChangeRow,
    RecentChangesFilters,
    log_rows,
    merge_recent_changes,
    revision_rows,
)
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def _operation(*, event: str, target_type: str, target_id: int | None, title: str, actor, when):
    """Create one operation-log row with an explicit timestamp."""
    return OperationLog.objects.create(
        event=event,
        target_type=target_type,
        target_id=target_id,
        target_title=title,
        actor=actor,
        actor_name=actor.username,
        created_at=when,
    )


def test_merge_interleaves_revisions_and_logs_newest_first(user, plain_user):
    """Rows from both sources share one newest-first order."""
    first = create_page(title="First", main_content="a", author=user).value
    second = create_page(title="Second", main_content="b", author=user).value
    assert first.current_revision is not None
    assert second.current_revision is not None
    base = timezone.now()
    Revision.objects.filter(pk=first.current_revision.pk).update(
        created_at=base - timedelta(minutes=5)
    )
    Revision.objects.filter(pk=second.current_revision.pk).update(created_at=base)
    block = block_user(target=plain_user, blocked_by=user)
    OperationLog.objects.filter(event="user.blocked", details__block_id=block.pk).update(
        created_at=base - timedelta(minutes=2)
    )

    result = merge_recent_changes(user, RecentChangesFilters(), 10, 1)

    assert [row.kind for row in result.rows] == [REVISION_KIND, LOG_KIND, REVISION_KIND]
    assert result.rows[0].revision_id == second.current_revision.pk
    assert result.rows[1].event == "user.blocked"
    assert result.rows[2].revision_id == first.current_revision.pk


def test_merged_pagination_is_a_union_without_gaps(user, plain_user):
    """Pages partition the merged union exactly once each."""
    base = timezone.now()
    for index in range(4):
        page = create_page(title=f"Paged {index}", main_content="x", author=user).value
        assert page.current_revision is not None
        Revision.objects.filter(pk=page.current_revision.pk).update(
            created_at=base - timedelta(minutes=index * 2)
        )
    for index in range(4):
        _operation(
            event="user.rights_changed",
            target_type="user",
            target_id=plain_user.pk,
            title=plain_user.username,
            actor=user,
            when=base - timedelta(minutes=index * 2 + 1),
        )

    whole = merge_recent_changes(user, RecentChangesFilters(), 20, 1)
    collected: list[RecentChangeRow] = []
    for number in (1, 2, 3):
        page_result = merge_recent_changes(user, RecentChangesFilters(), 3, number)
        assert page_result.paginator.count == 8
        collected.extend(page_result.rows)
    assert len(collected) == 8
    assert [row.sort_key for row in collected] == [row.sort_key for row in whole.rows]
    assert len({(row.kind, row.row_id) for row in collected}) == 8


def test_hidelog_removes_log_rows(user, plain_user):
    """``hide_log`` leaves only revision rows and updates the count."""
    create_page(title="Only Revision", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user)

    result = merge_recent_changes(user, RecentChangesFilters(hide_log=True), 10, 1)

    assert result.paginator.count == 1
    assert [row.kind for row in result.rows] == [REVISION_KIND]


def test_log_type_filter_narrows_log_rows(user, plain_user):
    """``log_type`` keeps only the requested dedicated log."""
    create_page(title="Typed", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user)
    _operation(
        event="user.rights_changed",
        target_type="user",
        target_id=plain_user.pk,
        title=plain_user.username,
        actor=user,
        when=timezone.now(),
    )

    blocks = merge_recent_changes(user, RecentChangesFilters(log_type="block"), 10, 1)
    uploads = merge_recent_changes(user, RecentChangesFilters(log_type="upload"), 10, 1)

    assert [row.event for row in blocks.rows if row.is_log] == ["user.blocked"]
    assert uploads.paginator.count == 1
    assert all(not row.is_log for row in uploads.rows)


def test_tag_filter_keeps_revision_rows_only(user, plain_user):
    """A change-tag filter never guesses at operation-log detail snapshots."""
    page = create_page(title="Tagged", main_content="x", author=user, tags=["rollback"]).value
    assert page.current_revision is not None
    _operation(
        event="user.rights_changed",
        target_type="user",
        target_id=plain_user.pk,
        title=plain_user.username,
        actor=user,
        when=timezone.now(),
    )

    result = merge_recent_changes(user, RecentChangesFilters(required_tags=("rollback",)), 10, 1)

    assert result.paginator.count == 1
    assert [row.revision_id for row in result.rows] == [page.current_revision.pk]


def test_delete_and_block_rows_follow_review_rights(user, plain_user):
    """Anonymous and reader callers see neither delete nor block log rows."""
    page = create_page(title="Delete Me", main_content="x", author=user).value
    assert page.current_revision is not None
    delete_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision.pk,
    )
    block_user(target=plain_user, blocked_by=user)
    reader = _member("user", "rc-reader")
    sysop = _member("sysop", "rc-sysop")

    assert log_rows(AnonymousUser(), RecentChangesFilters()) == []
    assert log_rows(reader, RecentChangesFilters()) == []
    events = {row.event for row in log_rows(sysop, RecentChangesFilters())}
    assert {"page.deleted", "user.blocked"} <= events


def test_hidden_block_target_is_redacted(user):
    """A hidden block keeps ``(hidden)`` for every recent-changes caller."""
    suppressor = _member("sysop", "hidden-suppressor")
    suppressor.groups.add(Group.objects.get(name="suppress"))
    sysop = _member("sysop", "hidden-outsider")
    target = make_user(username="secret-target")
    block_user(target=target, blocked_by=suppressor, hide_user=True)

    rows = [row for row in log_rows(sysop, RecentChangesFilters()) if row.event == "user.blocked"]

    assert len(rows) == 1
    assert rows[0].target_title == "(hidden)"
    assert rows[0].title == "(hidden)"
    assert "secret-target" not in str(rows[0].details)


def test_revision_rows_hide_suppressed_without_right(user):
    """A suppressed revision is absent unless the caller holds ``core.suppress_page``."""
    page = create_page(title="Suppressed", main_content="x", author=user).value
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(suppressed=True)
    reader = _member("user", "suppression-reader")
    suppressor = _member("suppress", "suppression-reviewer")

    reader_rows = revision_rows(reader, RecentChangesFilters())
    reviewer_rows = revision_rows(suppressor, RecentChangesFilters())

    assert reader_rows == []
    assert [row.revision_id for row in reviewer_rows] == [page.current_revision.pk]


def test_mixed_page_query_budget(user, plain_user, django_assert_num_queries):
    """A mixed page resolves pages, revisions and tags in a constant query count."""
    first = create_page(title="Budget A", main_content="a", author=user).value
    second = create_page(title="Budget B", main_content="b", author=user).value
    assert first.current_revision is not None
    assert second.current_revision is not None
    _operation(
        event="page.moved",
        target_type="page",
        target_id=first.pk,
        title="Budget A",
        actor=user,
        when=timezone.now(),
    )
    _operation(
        event="page.patrolled",
        target_type="revision",
        target_id=second.current_revision.pk,
        title="Budget B",
        actor=user,
        when=timezone.now(),
    )

    # Two counts, one revision query with two prefetches, one log query, two
    # batched target-namespace lookups and two block-restriction checks.
    with django_assert_num_queries(10):
        merge_recent_changes(user, RecentChangesFilters(), 10, 1)


def test_revision_actor_name_and_ip_filters(user):
    """Only real IP addresses participate in the database inet comparison."""
    named = create_page(title="Named edit", main_content="a", author=user).value
    anon = create_page(title="Anonymous edit", main_content="b", author=user).value
    assert anon.current_revision_id is not None
    Revision.objects.filter(pk=anon.current_revision_id).update(
        author=None, author_name="", author_ip="2001:db8::1"
    )

    def matched(actor):
        return [row.revision_id for row in revision_rows(user, RecentChangesFilters(user=actor))]

    assert matched("ALICE") == [named.current_revision_id]
    assert matched("2001:0db8::1") == [anon.current_revision_id]
    assert matched("not a user") == []
    assert matched("2001:db8::1%zone") == []
