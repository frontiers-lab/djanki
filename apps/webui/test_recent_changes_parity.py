"""Recent-changes parity: date windows, subpages, categorization, Atom, bookmarks."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client, override_settings
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, edit_page
from apps.core.titles import normalize_title
from apps.special.models import OperationLog
from apps.special.services.recent_changes import RecentChangesFilters, log_rows
from apps.user.models import RecentChangesBookmark
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _stamp_page(user, title: str, when):
    """Create a page and stamp its current revision with ``when``."""
    page = create_page(title=title, main_content="x", author=user).value
    assert page.current_revision is not None
    Revision.objects.filter(pk=page.current_revision.pk).update(created_at=when)
    return page


def _properties(title: str, categories: list[str]) -> dict:
    """Return a standard properties object naming ``categories``."""
    return {
        "schema": 1,
        "titles": {"primary": title, "aliases": []},
        "redirect": None,
        "categories": categories,
        "default_sort_key": "",
        "infobox": {},
    }


def _titles(response) -> set[str]:
    """Return page titles from the flat recent-changes rows."""
    return {row["page_title"] for row in response.context["rows"]}


def _revision_ids(response) -> set[int]:
    """Return revision ids from the flat recent-changes rows."""
    return {row["revision_id"] for row in response.context["rows"] if row["revision_id"]}


def test_from_and_to_combine_with_the_days_window(user):
    """``from``/``to`` are inclusive bounds and never widen the ``days`` window."""
    now = timezone.now()
    page = _stamp_page(user, "Window Page", now - timedelta(days=2))
    assert page.current_revision is not None
    revision_id = page.current_revision.pk
    client = Client()
    client.force_login(user)

    days_wins = client.get(
        "/recent-changes/",
        {"days": "1", "from": (now - timedelta(days=5)).isoformat()},
    )
    from_wins = client.get(
        "/recent-changes/",
        {"days": "5", "from": (now - timedelta(days=3)).isoformat()},
    )
    too_old = client.get(
        "/recent-changes/",
        {"days": "5", "to": (now - timedelta(days=3)).isoformat()},
    )
    bracketed = client.get(
        "/recent-changes/",
        {
            "days": "5",
            "from": (now - timedelta(days=5)).isoformat(),
            "to": (now - timedelta(days=1)).isoformat(),
        },
    )

    assert revision_id not in _revision_ids(days_wins)
    assert revision_id in _revision_ids(from_wins)
    assert revision_id not in _revision_ids(too_old)
    assert revision_id in _revision_ids(bracketed)


def test_date_only_from_includes_the_whole_day(user):
    """A date-only ``from`` starts at the beginning of that day."""
    now = timezone.now()
    yesterday = (now - timedelta(days=1)).date().isoformat()
    page = _stamp_page(user, "Dated Window Page", now - timedelta(hours=1))
    assert page.current_revision is not None
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/", {"days": "7", "from": yesterday})

    assert page.current_revision.pk in _revision_ids(response)


def test_invalid_from_is_a_bad_request(user):
    """A malformed timestamp or subpage title is rejected rather than ignored."""
    client = Client()
    client.force_login(user)

    bad_date = client.get("/recent-changes/", {"from": "not-a-date"})
    bad_subpage = client.get("/recent-changes/", {"subpageof": "#"})

    assert bad_date.status_code == 400
    assert bad_subpage.status_code == 400


def test_subpageof_uses_slash_boundaries_and_namespace(user):
    """``subpageof`` matches ``Title/…`` in its namespace, never a prefix twin."""
    now = timezone.now()
    _stamp_page(user, "Doc", now)
    child = _stamp_page(user, "Doc/Child", now + timedelta(seconds=1))
    grand = _stamp_page(user, "Doc/Child/Grand", now + timedelta(seconds=2))
    _stamp_page(user, "Docu", now + timedelta(seconds=3))
    talk_child = _stamp_page(user, "Talk:Doc/Child", now + timedelta(seconds=4))
    client = Client()
    client.force_login(user)

    main = client.get("/recent-changes/", {"subpageof": "Doc"})
    talk = client.get("/recent-changes/", {"subpageof": "Talk:Doc"})

    assert _titles(main) == {"Doc/Child", "Doc/Child/Grand"}
    assert child.current_revision_id in _revision_ids(main)
    assert grand.current_revision_id in _revision_ids(main)
    assert _revision_ids(talk) == {talk_child.current_revision_id}


def test_subpageof_applies_to_log_rows(user):
    """A page-target log row is kept only when its page is a subpage."""
    child = create_page(title="Log/Child", main_content="x", author=user).value
    OperationLog.objects.create(
        event="page.moved",
        target_type="page",
        target_id=child.pk,
        target_title="Log/Child",
        actor=user,
        actor_name=user.username,
        created_at=timezone.now(),
    )

    matching = log_rows(
        user,
        RecentChangesFilters(subpage_of=normalize_title("Log")),
    )
    unmatched = log_rows(
        user,
        RecentChangesFilters(subpage_of=normalize_title("Elsewhere")),
    )

    assert [row.title for row in matching] == ["Log/Child"]
    assert unmatched == []


def test_hidecategorization_drops_property_only_edits(user):
    """Property-only revisions disappear while main-slot edits stay visible."""
    page = create_page(title="Category Only Page", main_content="x", author=user).value
    assert page.current_revision is not None
    created_id = page.current_revision.pk
    property_edit = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=created_id,
        properties=_properties("Category Only Page", ["Category:People"]),
    ).value
    main_edit = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=property_edit.pk,
        main="new body",
    ).value
    client = Client()
    client.force_login(user)

    visible = client.get("/recent-changes/")
    hidden = client.get("/recent-changes/", {"hidecategorization": "1"})

    visible_ids = _revision_ids(visible)
    hidden_ids = _revision_ids(hidden)
    assert property_edit.pk in visible_ids
    assert created_id in hidden_ids
    assert main_edit.pk in hidden_ids
    assert property_edit.pk not in hidden_ids


@override_settings(DJANKI_RC_MAX_AGE_DAYS=3)
def test_days_is_clamped_to_the_configured_max_age(user):
    """``DJANKI_RC_MAX_AGE_DAYS`` bounds the window and the offered day options."""
    now = timezone.now()
    recent = _stamp_page(user, "Recent Retained", now - timedelta(days=2))
    old = _stamp_page(user, "Old Dropped", now - timedelta(days=5))
    assert recent.current_revision is not None
    assert old.current_revision is not None
    client = Client()
    client.force_login(user)

    default = client.get("/recent-changes/")
    requested = client.get("/recent-changes/", {"days": "3650"})

    assert recent.current_revision.pk in _revision_ids(default)
    assert old.current_revision.pk not in _revision_ids(default)
    assert requested.context["filters"]["days"] == 3
    assert max(requested.context["days_options"]) <= 3


def test_atom_feed_is_available_by_path_and_format(user):
    """Both the atom route and ``?format=atom`` serve Atom 1.0 entries."""
    create_page(title="Atom Feed Page", main_content="x", author=user)

    by_path = Client().get("/recent-changes/feed/atom/")
    by_format = Client().get("/recent-changes/feed/", {"format": "atom"})

    assert by_path.status_code == 200
    assert by_path["Content-Type"].startswith("application/atom+xml")
    body = by_path.content.decode()
    assert "<feed" in body
    assert "<entry>" in body
    assert "Atom Feed Page" in body
    assert by_format["Content-Type"].startswith("application/atom+xml")


def test_saved_bookmark_sanitizes_and_applies_filters(user):
    """Saving keeps only known filters; applying reuses them and the highlight rule."""
    create_page(title="Widget Shop", main_content="x", author=user)
    client = Client()
    client.force_login(user)

    saved = client.post(
        "/recent-changes/",
        {
            "action": "save_bookmark",
            "name": "Widgets",
            "query": "hidebots=1&days=14&page=2&highlight=9&evil=1",
            "highlight_field": "title",
            "highlight_pattern": "widget",
            "highlight_css_class": "rc-hot",
        },
    )

    assert saved.status_code == 302
    bookmark = RecentChangesBookmark.objects.get(user=user, name="Widgets")
    assert bookmark.query == "hidebots=1&days=14"
    assert bookmark.highlight_field == "title"
    assert bookmark.highlight_css_class == "rc-hot"

    applied = client.get(
        "/recent-changes/",
        {"hidebots": "1", "days": "14", "highlight": str(bookmark.pk)},
    )
    body = applied.content.decode()

    assert applied.status_code == 200
    assert applied.context["filters"]["days"] == 14
    assert applied.context["filters"]["hide_bots"] is True
    assert 'class="rc-hot"' in body


def test_bookmarks_and_highlight_rules_are_owner_scoped(user):
    """Another reader never sees, applies or deletes someone else's bookmark."""
    create_page(
        title="Private Widget",
        main_content="x",
        author=user,
        tags=["rollback"],
    )
    owner = Client()
    owner.force_login(user)
    owner.post(
        "/recent-changes/",
        {
            "action": "save_bookmark",
            "name": "Owner Only",
            "query": "",
            "highlight_field": "tag",
            "highlight_pattern": "rollback",
            "highlight_css_class": "rc-owner",
        },
    )
    bookmark = RecentChangesBookmark.objects.get(user=user, name="Owner Only")
    other = make_user(username="bookmark-other")
    other_client = Client()
    other_client.force_login(other)

    owner_applied = owner.get(
        "/recent-changes/",
        {"highlight": str(bookmark.pk)},
    ).content.decode()
    listing = other_client.get("/recent-changes/").content.decode()
    applied = other_client.get(
        "/recent-changes/",
        {"highlight": str(bookmark.pk)},
    ).content.decode()
    deleted = other_client.post(
        "/recent-changes/",
        {"action": "delete_bookmark", "bookmark_id": str(bookmark.pk)},
    )

    assert "rc-owner" in owner_applied
    assert "Owner Only" not in listing
    assert "rc-owner" not in applied
    assert deleted.status_code == 302
    assert RecentChangesBookmark.objects.filter(pk=bookmark.pk).exists()


def test_anonymous_cannot_save_a_bookmark(user):
    """Saving a filter requires a signed-in reader."""
    response = Client().post(
        "/recent-changes/",
        {"action": "save_bookmark", "name": "Anon", "query": "days=7"},
    )

    assert response.status_code == 403
    assert not RecentChangesBookmark.objects.exists()


def test_invalid_highlight_class_does_not_save(user):
    """A CSS class outside the identifier grammar is rejected."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/recent-changes/",
        {
            "action": "save_bookmark",
            "name": "Unsafe",
            "query": "",
            "highlight_field": "title",
            "highlight_pattern": "x",
            "highlight_css_class": 'x" onclick="evil',
        },
    )

    assert response.status_code == 302
    assert not RecentChangesBookmark.objects.exists()
