"""Tests for page-grouped recent changes and the bounded group scan."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, edit_page
from apps.special.models import OperationLog
from apps.special.services.recent_changes import (
    RecentChangesFilters,
    group_recent_changes,
    group_recent_change_rows,
    log_rows,
    revision_rows,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def _page_at(user, title: str, when):
    """Create a page and stamp its first revision with ``when``."""
    page = create_page(title=title, main_content="x", author=user).value
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(created_at=when)
    return page


def _edit_at(page, user, when, main: str = "y"):
    """Add a revision to ``page`` and stamp it with ``when``."""
    result = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id or 0,
        main=main,
    )
    Revision.objects.filter(pk=result.value.pk).update(created_at=when)
    page.refresh_from_db()
    return result.value


def test_group_rows_order_by_newest_and_count(user):
    """The newest group comes first and its count covers every scanned row."""
    base = timezone.now()
    page_a = _page_at(user, "Group A", base - timedelta(minutes=5))
    _edit_at(page_a, user, base - timedelta(minutes=2))
    _edit_at(page_a, user, base)
    page_b = _page_at(user, "Group B", base - timedelta(minutes=4))

    result = group_recent_changes(user, RecentChangesFilters(), 10, 1)

    assert [group.title for group in result.groups] == ["Group A", "Group B"]
    first, second = result.groups
    assert first.count == 3
    assert first.timestamp == base
    assert second.count == 1
    assert second.timestamp == base - timedelta(minutes=4)
    assert result.total_rows == 4
    assert result.paginator.count == 2
    assert not result.truncated
    assert page_b.pk == second.page_id


def test_group_preview_and_remaining_split(user):
    """A group shows five rows and keeps the rest for the disclosure."""
    base = timezone.now()
    page = _page_at(user, "Long History", base - timedelta(minutes=10))
    for index in range(6):
        _edit_at(page, user, base - timedelta(minutes=index))

    result = group_recent_changes(user, RecentChangesFilters(), 10, 1)

    group = result.groups[0]
    assert group.count == 7
    assert len(group.rows) == 5
    assert len(group.remaining) == 2
    assert [row.timestamp for row in group.rows] == sorted(
        (row.timestamp for row in group.rows), reverse=True
    )


def test_grouped_pagination_partitions_groups(user):
    """Pages partition groups, not rows, and keep the newest-first order."""
    base = timezone.now()
    pages = [
        _page_at(user, f"Paged Group {index}", base - timedelta(minutes=index))
        for index in range(5)
    ]

    collected: list = []
    for number in (1, 2, 3):
        page_result = group_recent_changes(user, RecentChangesFilters(), 2, number)
        assert page_result.paginator.count == 5
        assert page_result.paginator.num_pages == 3
        collected.extend(page_result.groups)

    assert len(collected) == 5
    assert [group.page_id for group in collected] == [page.pk for page in pages]
    assert len({group.page_id for group in collected}) == 5


def test_grouped_merges_revision_and_page_log(user):
    """A revision and a log row targeting the same page share one group."""
    base = timezone.now()
    page = _page_at(user, "Shared Target", base - timedelta(minutes=5))
    OperationLog.objects.create(
        event="page.moved",
        target_type="page",
        target_id=page.pk,
        target_title="Shared Target",
        actor=user,
        actor_name=user.username,
        created_at=base,
    )

    result = group_recent_changes(user, RecentChangesFilters(), 10, 1)

    assert len(result.groups) == 1
    group = result.groups[0]
    assert group.page_id == page.pk
    assert group.count == 2
    assert {row.kind for row in group.rows} == {"revision", "log"}


def test_grouped_respects_hidelog_and_namespace_filters(user, plain_user):
    """Grouped output keeps the shared hide-log and namespace filters."""
    base = timezone.now()
    _page_at(user, "Filtered Main", base)
    OperationLog.objects.create(
        event="user.rights_changed",
        target_type="user",
        target_id=plain_user.pk,
        target_title=plain_user.username,
        actor=user,
        actor_name=user.username,
        created_at=base,
    )

    hidden = group_recent_changes(user, RecentChangesFilters(hide_log=True), 10, 1)
    narrowed = group_recent_changes(
        user,
        RecentChangesFilters(namespaces=(999,)),
        10,
        1,
    )

    assert [group.title for group in hidden.groups] == ["Filtered Main"]
    assert narrowed.groups == ()
    assert narrowed.total_rows == 0


def test_grouped_hides_suppressed_rows_without_right(user):
    """A suppressed revision contributes no group to a reader."""
    base = timezone.now()
    page = _page_at(user, "Suppressed Group", base)
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(suppressed=True)
    reader = _member("user", "group-reader")
    suppressor = _member("suppress", "group-suppressor")

    reader_result = group_recent_changes(reader, RecentChangesFilters(), 10, 1)
    reviewer_result = group_recent_changes(suppressor, RecentChangesFilters(), 10, 1)

    assert reader_result.groups == ()
    assert [group.title for group in reviewer_result.groups] == ["Suppressed Group"]


def test_group_rows_handles_target_rows_without_page_id(user, plain_user):
    """User targets with no page id group by their log target identity."""
    base = timezone.now()
    rows = [
        OperationLog.objects.create(
            event="user.rights_changed",
            target_type="user",
            target_id=plain_user.pk,
            target_title=plain_user.username,
            actor=user,
            actor_name=user.username,
            created_at=base - timedelta(minutes=index),
        )
        for index in range(2)
    ]
    assert rows

    grouped = group_recent_change_rows(log_rows(user, RecentChangesFilters()))

    assert len(grouped) == 1
    assert grouped[0].count == 2
    assert grouped[0].target_type == "user"


def test_revision_rows_still_flat_for_parity(user):
    """The flat revision selector is unchanged by grouping support."""
    base = timezone.now()
    _page_at(user, "Flat Parity", base)

    rows = revision_rows(user, RecentChangesFilters())

    assert [row.title for row in rows] == ["Flat Parity"]
