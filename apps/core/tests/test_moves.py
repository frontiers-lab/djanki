"""Tests for moves, redirects and title swaps."""

import pytest

from apps.core.exceptions import TitleConflict
from apps.core.services.moves import move_page
from apps.core.services.pages import create_page
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title

pytestmark = pytest.mark.django_db


def test_move_creates_redirect(user, page):
    """A rename creates a redirect page and the old title resolves through it."""
    result = move_page(
        page_id=page.pk,
        new_title="New Main Page",
        author=user,
        base_revid=page.current_revision_id,
    ).value

    assert result.redirect_page is not None
    resolution = resolve_title("Main Page")
    assert resolution.is_redirect is True
    assert resolution.page.pk == page.pk
    assert resolution.canonical_binding.display_title == "New Main Page"


def test_move_to_occupied_title_fails(user, page):
    """A normal move does not steal an occupied primary title."""
    other = create_page(title="Other Page", main_content="Other", author=user).value

    with pytest.raises(TitleConflict):
        move_page(
            page_id=page.pk,
            new_title="Other Page",
            author=user,
            base_revid=page.current_revision_id,
            conflict_policy="fail",
        )
    assert other.pk != page.pk


def test_swap_exchanges_primary_titles(user, page):
    """Swap mode exchanges the primary titles of two pages."""
    other = create_page(title="Other Page", main_content="Other", author=user).value

    result = move_page(
        page_id=page.pk,
        new_title="Other Page",
        author=user,
        base_revid=page.current_revision_id,
        conflict_policy="swap",
    ).value

    page.refresh_from_db()
    other.refresh_from_db()
    assert result.target_page is not None
    assert result.target_page.pk == other.pk
    assert page.primary_title == "Other Page"
    assert other.primary_title == "Main Page"


def test_swap_preserves_each_pages_additional_slots(user):
    """A title exchange should reuse each page's own extra content objects."""
    pages = [
        create_page(
            title=title,
            main_content=title,
            author=user,
            additional_slots={"footer": ("text", title), role: ("json", {"value": title})},
        ).value
        for title, role in [("First", "meta1"), ("Second", "meta2")]
    ]
    before = []
    for page in pages:
        current = page.current_revision
        assert current is not None
        before.append(get_revision_state(current))
    base_revid = pages[0].current_revision_id
    assert base_revid is not None
    move_page(
        page_id=pages[0].pk,
        new_title="Second",
        author=user,
        base_revid=base_revid,
        conflict_policy="swap",
    )
    for page, old in zip(pages, before, strict=True):
        page.refresh_from_db()
        current = page.current_revision
        assert current is not None
        new = get_revision_state(current)
        assert new.keys() == old.keys()
        for role in old.keys() - {"properties"}:
            assert new[role].pk == old[role].pk
