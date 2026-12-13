"""Browser recent-changes rendering for interleaved revision and log rows."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_recent_changes_interleaves_log_rows_by_default(user, plain_user):
    """The default page includes log rows with a log-type chip and target link."""
    create_page(title="Recent UI Page", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="ui-block-reason")
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")
    body = response.content.decode()

    assert response.status_code == 200
    assert "Recent UI Page" in body
    assert "ui-block-reason" in body
    assert "Block log" in body
    assert "/contributions/bob" in body
    assert body.index("ui-block-reason") < body.index("Recent UI Page")


def test_recent_changes_hidelog_keeps_revision_rows(user, plain_user):
    """``hidelog=1`` removes log rows but keeps revisions."""
    create_page(title="Kept Revision", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="hidden-block-reason")
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/", {"hidelog": "1"})
    body = response.content.decode()

    assert "Kept Revision" in body
    assert "hidden-block-reason" not in body


def test_recent_changes_logtype_filters_log_rows(user, plain_user):
    """``logtype`` narrows log rows without removing revisions."""
    create_page(title="Typed Revision", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="typed-block-reason")
    client = Client()
    client.force_login(user)

    blocks = client.get("/recent-changes/", {"logtype": "block"})
    uploads = client.get("/recent-changes/", {"logtype": "upload"})

    assert "typed-block-reason" in blocks.content.decode()
    assert "Typed Revision" in blocks.content.decode()
    assert "typed-block-reason" not in uploads.content.decode()
    assert "Typed Revision" in uploads.content.decode()


def test_recent_changes_visibility_for_reader_and_sysop(user, plain_user):
    """Block rows require the block right; delete rows require deleted review."""
    page = create_page(title="Deleted Secret Page", main_content="x", author=user).value
    assert page.current_revision is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision.pk)
    block_user(target=plain_user, blocked_by=user, reason="privileged-block-reason")
    reader = _member("user", "ui-reader")
    sysop = _member("sysop", "ui-sysop")

    anonymous = Client().get("/recent-changes/")
    reader_response = Client()
    reader_response.force_login(reader)
    reader_body = reader_response.get("/recent-changes/").content.decode()
    sysop_client = Client()
    sysop_client.force_login(sysop)
    sysop_body = sysop_client.get("/recent-changes/").content.decode()

    assert "privileged-block-reason" not in anonymous.content.decode()
    assert "privileged-block-reason" not in reader_body
    assert "Deleted Secret Page" not in reader_body
    assert "privileged-block-reason" in sysop_body
    assert "Deleted Secret Page" in sysop_body


def test_recent_changes_empty_state():
    """A wiki with no rows renders the empty state."""
    response = Client().get("/recent-changes/")

    assert response.status_code == 200
    assert "No changes match these filters" in response.content.decode()


def _stamp_page(user, title: str, when):
    """Create a page and stamp its first revision with ``when``."""
    page = create_page(title=title, main_content="x", author=user).value
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(created_at=when)
    return page


def test_recent_changes_grouped_view_renders_preview_and_disclosure(user):
    """Grouped mode shows five rows per group and a details "show all"."""
    base = timezone.now()
    page = _stamp_page(user, "Grouped History", base)
    revision_id = page.current_revision_id or 0
    for index in range(6):
        result = edit_page(
            page_id=page.pk,
            author=user,
            base_revid=revision_id,
            main=f"revision {index}",
        )
        revision_id = result.value.pk
        Revision.objects.filter(pk=revision_id).update(
            created_at=base + timedelta(minutes=index + 1)
        )

    client = Client()
    client.force_login(user)
    response = client.get("/recent-changes/", {"group": "page"})
    body = response.content.decode()

    assert response.status_code == 200
    assert response.context["group_by_page"] is True
    assert "rc-group" in body
    assert "Show all 7 changes" in body
    assert "<details" in body
    groups = response.context["groups"]
    assert len(groups) == 1
    assert groups[0]["count"] == 7
    assert len(groups[0]["rows"]) == 5
    assert len(groups[0]["remaining_rows"]) == 2


def test_recent_changes_grouped_order_and_pagination_over_groups(user):
    """Groups page newest first and the pager moves two groups at a time."""
    base = timezone.now()
    for index in range(4):
        _stamp_page(user, f"Group Page {index}", base - timedelta(minutes=index))
    client = Client()
    client.force_login(user)

    first = client.get("/recent-changes/", {"group": "page", "limit": "2"})
    second = client.get("/recent-changes/", {"group": "page", "limit": "2", "page": "2"})

    assert [group["title"] for group in first.context["groups"]] == [
        "Group Page 0",
        "Group Page 1",
    ]
    assert [group["title"] for group in second.context["groups"]] == [
        "Group Page 2",
        "Group Page 3",
    ]
    assert first.context["page_obj"].paginator.count == 4
    assert first.context["page_obj"].paginator.num_pages == 2
    assert second.context["page_obj"].has_next is False
    assert "page=2" in first.content.decode()


def test_recent_changes_grouped_keeps_filters(user, plain_user):
    """Grouped mode keeps the hide-log filter and the revision stream."""
    _stamp_page(user, "Grouped Kept Revision", timezone.now())
    block_user(target=plain_user, blocked_by=user, reason="grouped-hidden-log-reason")
    client = Client()
    client.force_login(user)

    visible = client.get("/recent-changes/", {"group": "page"}).content.decode()
    hidden = client.get(
        "/recent-changes/",
        {"group": "page", "hidelog": "1"},
    ).content.decode()

    assert "grouped-hidden-log-reason" in visible
    assert "Grouped Kept Revision" in visible
    assert "grouped-hidden-log-reason" not in hidden
    assert "Grouped Kept Revision" in hidden


def test_recent_changes_toggle_hooks(user):
    """The filter bar carries the group and live client hooks."""
    client = Client()
    client.force_login(user)

    default = client.get("/recent-changes/").content.decode()
    enabled = client.get(
        "/recent-changes/",
        {"group": "page", "live": "1"},
    ).content.decode()

    assert 'name="group" value="page"' in default
    assert "data-rc-live" in default
    assert 'data-rc-updates-url="/recent-changes/updates/"' in default
    assert "data-rc-live-notice" in default
    assert 'name="group" value="page" checked' in enabled
    assert 'name="live" value="1" data-rc-live checked' in enabled


def test_recent_changes_grouped_never_shows_suppressed(user, plain_user):
    """A suppressed revision and its page never enter a grouped reader view."""
    page = _stamp_page(user, "Suppressed Grouped Page", timezone.now())
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(suppressed=True)
    reader = _member("user", "grouped-suppressed-reader")
    client = Client()
    client.force_login(reader)

    body = client.get("/recent-changes/", {"group": "page"}).content.decode()

    assert "Suppressed Grouped Page" not in body
    assert f"/r/{page.current_revision.pk}" not in body


def _since(minutes: int = 10) -> str:
    """Return an ISO timestamp a few minutes in the past."""
    return (timezone.now() - timedelta(minutes=minutes)).isoformat()


def test_updates_endpoint_returns_rows_newer_than_since(user):
    """A valid ``since`` returns new visible rows and the newest timestamp."""
    page = create_page(title="Live Update Page", main_content="x", author=user).value
    assert page.current_revision is not None

    response = Client().get("/recent-changes/updates/", {"since": _since()})
    payload = response.json()

    assert response.status_code == 200
    assert payload["latest"]
    revision_ids = {row["revision_id"] for row in payload["rows"] if not row["is_log"]}
    assert page.current_revision.pk in revision_ids


def test_updates_endpoint_rejects_missing_or_invalid_since():
    """``since`` is mandatory and must parse as ISO-8601."""
    missing = Client().get("/recent-changes/updates/")
    invalid = Client().get("/recent-changes/updates/", {"since": "not-a-date"})

    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "invalid_since"
    assert invalid.status_code == 400


def test_updates_endpoint_requires_read_permission(user):
    """Anonymous polling is refused when anonymous reading is disabled."""
    create_page(title="Closed Wiki Page", main_content="x", author=user)
    site = SiteConfig.get_solo()
    site.anonymous_read = False
    site.save(update_fields=["anonymous_read"])

    response = Client().get("/recent-changes/updates/", {"since": _since()})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_denied"


def test_updates_endpoint_hides_suppressed_rows(user, plain_user):
    """A suppressed revision never appears in the JSON stream."""
    page = create_page(title="Live Suppressed Page", main_content="x", author=user).value
    assert page.current_revision is not None
    revision_id = page.current_revision.pk
    Revision.objects.filter(pk=revision_id).update(suppressed=True)
    reader = _member("user", "live-suppressed-reader")
    client = Client()
    client.force_login(reader)

    response = client.get("/recent-changes/updates/", {"since": _since()})

    assert response.status_code == 200
    body = response.content.decode()
    assert "Live Suppressed Page" not in body
    assert f'"revision_id": {revision_id}' not in body


def test_updates_endpoint_applies_filters(user, plain_user):
    """``hidelog`` and ``user`` narrow the JSON rows exactly as the page does."""
    create_page(title="Live Filtered Page", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="live-block-reason")
    other_author = make_user(username="carol", superuser=True)
    other = create_page(
        title="Live Other Author",
        main_content="x",
        author=other_author,
    ).value
    assert other.current_revision is not None

    no_logs = (
        Client()
        .get(
            "/recent-changes/updates/",
            {"since": _since(), "hidelog": "1"},
        )
        .json()
    )
    by_author = (
        Client()
        .get(
            "/recent-changes/updates/",
            {"since": _since(), "user": other_author.username},
        )
        .json()
    )

    assert all(not row["is_log"] for row in no_logs["rows"])
    assert {row["page_title"] for row in by_author["rows"]} == {"Live Other Author"}


def test_updates_endpoint_is_strictly_newer_and_bounded(user):
    """Rows at ``since`` are excluded and ``limit`` bounds the batch."""
    base = timezone.now()
    page = _stamp_page(user, "Live Strict Page", base)

    unchanged = (
        Client()
        .get(
            "/recent-changes/updates/",
            {"since": base.isoformat()},
        )
        .json()
    )
    assert unchanged["rows"] == []
    assert unchanged["latest"] == base.isoformat()

    for index in range(4):
        _stamp_page(user, f"Live Bound {index}", base + timedelta(minutes=index + 1))
    bounded = (
        Client()
        .get(
            "/recent-changes/updates/",
            {"since": base.isoformat(), "limit": "2"},
        )
        .json()
    )
    assert len(bounded["rows"]) <= 2
    assert page.current_revision is not None
