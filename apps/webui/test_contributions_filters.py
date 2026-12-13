"""Web contribution filters and deleted-contribution visibility."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, delete_page, edit_page
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _reader(username: str = "reader"):
    """Create a regular account that may read pages."""
    account = make_user(username=username)
    account.groups.add(Group.objects.get(name="user"))
    return account


def _author():
    """Create the account whose contributions the tests list."""
    return _reader("contributor")


def test_contributions_hide_minor_and_top_only(user):
    """``hideminor`` drops minor edits and ``top`` keeps current revisions."""
    author = _author()
    page = create_page(title="Filter Page", main_content="one", author=author).value
    first = page.current_revision_id
    assert first is not None
    second = edit_page(
        page_id=page.pk, author=author, base_revid=first, main="two", minor=True
    ).value
    client = Client()
    client.force_login(user)

    all_rows = client.get("/contributions/contributor")
    minor_hidden = client.get("/contributions/contributor", {"hideminor": "1"})
    top_rows = client.get("/contributions/contributor", {"top": "1"})

    assert {row["revision"].pk for row in all_rows.context["rows"]} == {first, second.pk}
    assert [row["revision"].pk for row in minor_hidden.context["rows"]] == [first]
    assert [row["revision"].pk for row in top_rows.context["rows"]] == [second.pk]


def test_contributions_namespace_and_tag_filters(user):
    """Namespace and change-tag filters narrow the listing."""
    author = _author()
    tagged = create_page(
        title="Tagged Contribution",
        main_content="x",
        author=author,
        tags=["rollback"],
    ).value
    plain = create_page(title="Plain Contribution", main_content="x", author=author).value
    create_page(
        title="Talk Contribution",
        main_content="x",
        author=author,
        namespace=1,
    )
    client = Client()
    client.force_login(user)

    tagged_rows = client.get("/contributions/contributor", {"tag": "rollback"})
    talk_rows = client.get("/contributions/contributor", {"namespace": "1"})

    assert [row["revision"].page_id for row in tagged_rows.context["rows"]] == [tagged.pk]
    talk_pages = {row["revision"].page_id for row in talk_rows.context["rows"]}
    assert talk_pages
    assert plain.pk not in talk_pages
    assert all(row["revision"].page.namespace == 1 for row in talk_rows.context["rows"])


def test_contributions_month_and_date_range(user):
    """``month`` and ``start``/``end`` constrain the revision timestamps."""
    author = _author()
    page = create_page(title="Dated Contribution", main_content="one", author=author).value
    first = page.current_revision_id
    assert first is not None
    second = edit_page(page_id=page.pk, author=author, base_revid=first, main="two").value
    zone = ZoneInfo("Asia/Shanghai")
    Revision.objects.filter(pk=first).update(created_at=datetime(2025, 1, 15, 12, tzinfo=zone))
    Revision.objects.filter(pk=second.pk).update(created_at=datetime(2025, 2, 15, 12, tzinfo=zone))
    client = Client()
    client.force_login(user)

    january = client.get("/contributions/contributor", {"month": "2025-01"})
    ranged = client.get(
        "/contributions/contributor",
        {"start": "2025-02-01", "end": "2025-02-28"},
    )

    assert [row["revision"].pk for row in january.context["rows"]] == [first]
    assert [row["revision"].pk for row in ranged.context["rows"]] == [second.pk]


def test_contributions_deleted_visibility_requires_review_right(user, plain_user):
    """Deleted pages appear only when a reviewer asks for deleted contributions."""
    author = _author()
    page = create_page(title="Deleted Contribution", main_content="x", author=author).value
    create_page(title="Live Contribution", main_content="x", author=author)
    assert page.current_revision_id is not None
    delete_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        reason="test",
    )
    reviewer_client = Client()
    reviewer_client.force_login(user)
    plain_user.groups.add(Group.objects.get(name="user"))
    reader_client = Client()
    reader_client.force_login(plain_user)

    reviewer_default = reviewer_client.get("/contributions/contributor")
    reviewer_deleted = reviewer_client.get("/contributions/contributor", {"deleted": "1"})
    reader_deleted = reader_client.get("/contributions/contributor", {"deleted": "1"})

    assert b"Deleted Contribution" not in reviewer_default.content
    assert b"Deleted Contribution" in reviewer_deleted.content
    assert b"Live Contribution" not in reviewer_deleted.content
    assert b"Deleted Contribution" not in reader_deleted.content


def test_contributions_invalid_date_filter_is_ignored(user):
    """A malformed date filter still renders the profile and its rows."""
    author = _author()
    create_page(title="Bad Date Page", main_content="x", author=author)
    client = Client()
    client.force_login(user)

    response = client.get("/contributions/contributor", {"month": "nonsense"})

    assert response.status_code == 200
    assert [row["revision"].page.primary_title for row in response.context["rows"]] == [
        "Bad Date Page"
    ]


def test_contributions_timestamps_use_current_timezone():
    """The bound parser turns a date-only end into the last microsecond of that day."""
    from apps.user.services.contributions import resolve_contribution_bounds

    start, end = resolve_contribution_bounds(start="2025-01-01", end="2025-01-31")

    assert start is not None and end is not None
    assert start.date().isoformat() == "2025-01-01"
    assert end.date().isoformat() == "2025-01-31"
    assert timezone.localtime(end).time().isoformat() == "23:59:59.999999"
