"""Tests for category binding projection."""

import pytest

from apps.core.services.moves import move_page
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.core.services.revisions import get_revision_state
from apps.property.models import CategoryBinding
from apps.property.selectors import category_members, hidden_category_keys
from apps.property.services.categories import rebuild_category_bindings

pytestmark = pytest.mark.django_db


def properties(categories, title="Main Page"):
    """Return a complete properties object with the given categories."""
    return {
        "schema": 1,
        "titles": {"primary": title, "aliases": []},
        "categories": categories,
    }


def test_create_page_syncs_categories(user):
    """Categories in the properties slot create active bindings."""
    page = create_page(
        title="Main Page",
        main_content="Hello",
        author=user,
        properties=properties(["Category:People", "Category:Stubs"]),
    ).value

    active = page.category_bindings.filter(released_at__isnull=True)
    assert active.count() == 2
    assert set(active.values_list("display_title", flat=True)) == {"People", "Stubs"}


def test_removed_category_keeps_history(user):
    """Removing a category releases its binding without deleting history."""
    page = create_page(
        title="Main Page",
        main_content="Hello",
        author=user,
        properties=properties(["Category:People", "Category:Stubs"]),
    ).value
    revid = page.current_revision_id
    assert revid is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=revid,
        properties=properties(["Category:People"]),
    )

    released = CategoryBinding.objects.get(
        page=page,
        normalized_title="stubs",
        released_at__isnull=False,
    )
    assert released.page_id == page.pk
    assert page.category_bindings.filter(released_at__isnull=True).count() == 1


def test_multiple_pages_can_share_a_category(user):
    """Category membership is not globally unique across pages."""
    first = create_page(
        title="First",
        main_content="One",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "First", "aliases": []},
            "categories": ["Category:People"],
        },
    ).value
    second = create_page(
        title="Second",
        main_content="Two",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Second", "aliases": []},
            "categories": ["Category:People"],
        },
    ).value

    assert (
        CategoryBinding.objects.filter(
            normalized_title="people",
            released_at__isnull=True,
        ).count()
        == 2
    )
    assert first.pk != second.pk


def test_delete_releases_categories(user):
    """Soft-deleting a page releases its category bindings."""
    page = create_page(
        title="Main Page",
        main_content="Hello",
        author=user,
        properties=properties(["Category:People"]),
    ).value
    revid = page.current_revision_id
    assert revid is not None
    delete_page(
        page_id=page.pk,
        author=user,
        base_revid=revid,
    )
    assert page.category_bindings.filter(released_at__isnull=True).count() == 0


def test_rebuild_is_idempotent(user):
    """A healthy category projection reports no changes."""
    create_page(
        title="Main Page",
        main_content="Hello",
        author=user,
        properties=properties(["Category:People"]),
    )
    report = rebuild_category_bindings(check_only=True)
    assert report.released == 0
    assert report.created == 0


def test_sort_keys_and_defaults_order_category_members(user):
    """Explicit keys, the default key and the page title order members."""
    create_page(
        title="Zebra",
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Zebra", "aliases": []},
            "categories": ["Category:Animals"],
            "default_sort_key": "zzz",
        },
    )
    create_page(
        title="Aardvark",
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Aardvark", "aliases": []},
            "categories": [{"title": "Category:Animals", "sort_key": "2"}],
        },
    )
    create_page(
        title="Cat",
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Cat", "aliases": []},
            "categories": [{"title": "Category:Animals", "sort_key": "1"}],
            "default_sort_key": "zzz",
        },
    )

    ordered = list(category_members("animals").values_list("sort_key", flat=True))

    assert ordered == ["1", "2", "zzz"]


def test_default_sort_key_applies_to_all_members(user):
    """A page-level default sort key applies when an entry has no explicit key."""
    page = create_page(
        title="Main Page",
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Main Page", "aliases": []},
            "categories": ["Category:People"],
            "default_sort_key": "Main",
        },
    ).value

    binding = page.category_bindings.get(released_at__isnull=True)
    assert binding.sort_key == "Main"


def test_object_and_string_category_entries_mix(user):
    """Both property entry shapes can be used in one page."""
    page = create_page(
        title="Mixed",
        main_content="",
        author=user,
        properties=properties(
            [
                "Category:People",
                {"title": "Category:Stubs", "sort_key": "Mixed"},
            ],
            title="Mixed",
        ),
    ).value

    keys = dict(
        page.category_bindings.filter(released_at__isnull=True).values_list(
            "normalized_title", "sort_key"
        )
    )
    assert keys == {"people": "Mixed", "stubs": "Mixed"}


def test_changing_a_sort_key_releases_the_old_binding(user):
    """Sort key changes are revisioned like display title changes."""
    page = create_page(
        title="Sortable",
        main_content="",
        author=user,
        properties=properties([{"title": "Category:People", "sort_key": "A"}], title="Sortable"),
    ).value
    revid = page.current_revision_id
    assert revid is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=revid,
        properties=properties([{"title": "Category:People", "sort_key": "B"}], title="Sortable"),
    )

    assert CategoryBinding.objects.filter(
        page=page,
        normalized_title="people",
        released_at__isnull=False,
        sort_key="A",
    ).exists()
    assert (
        CategoryBinding.objects.get(
            page=page, normalized_title="people", released_at__isnull=True
        ).sort_key
        == "B"
    )


def test_rebuild_detects_sort_key_drift(user):
    """Check mode counts bindings whose effective sort key is stale."""
    page = create_page(
        title="Drifted",
        main_content="",
        author=user,
        properties=properties(["Category:People"], title="Drifted"),
    ).value
    CategoryBinding.objects.filter(page=page).update(sort_key="stale")

    report = rebuild_category_bindings(check_only=True)

    assert report.released == 1
    assert report.created == 1


def test_moving_a_member_updates_its_derived_sort_key(user):
    """A moved page without an explicit sort key re-sorts under its new title."""
    page = create_page(
        title="Zebra",
        main_content="",
        author=user,
        properties=properties(["Category:People"], title="Zebra"),
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None

    move_page(
        page_id=page.pk,
        new_title="Aardvark",
        author=user,
        base_revid=base_revid,
    )

    binding = CategoryBinding.objects.get(
        page=page, normalized_title="people", released_at__isnull=True
    )
    assert binding.sort_key == "Aardvark"


def test_hidden_category_detects_the_magic_word(user):
    """A category page containing __HIDDENCAT__ is reported as hidden."""
    create_page(
        title="Hidden",
        namespace=14,
        main_content="Maintenance only __HIDDENCAT__",
        author=user,
    )
    create_page(title="Visible", namespace=14, main_content="Ordinary", author=user)

    assert hidden_category_keys({"hidden", "visible", "missing"}) == {"hidden"}


def test_moving_category_updates_member_properties_and_history(user):
    """Moving a category page revises members and preserves binding history."""
    category_page = create_page(
        title="Old Category",
        main_content="",
        author=user,
        namespace=14,
    ).value
    member = create_page(
        title="Category Member",
        main_content="Content",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Category Member", "aliases": []},
            "categories": ["Category:Old Category"],
        },
    ).value

    category_base_revid = category_page.current_revision_id
    assert category_base_revid is not None
    move_page(
        page_id=category_page.pk,
        new_title="New Category",
        author=user,
        base_revid=category_base_revid,
    )

    member.refresh_from_db()
    member_revision = member.current_revision
    assert member_revision is not None
    properties_content = get_revision_state(member_revision)["properties"]
    assert properties_content.as_json()["categories"] == ["Category:New Category"]
    old_binding = CategoryBinding.objects.get(
        page=member,
        normalized_title="old category",
        released_at__isnull=False,
    )
    assert old_binding.released_revision_id == member.current_revision_id
    assert CategoryBinding.objects.filter(
        page=member,
        normalized_title="new category",
        released_at__isnull=True,
    ).exists()


def test_swapping_category_pages_swaps_member_properties(user):
    """A simultaneous category title swap does not route memberships twice."""
    first_category = create_page(
        title="First Category",
        main_content="",
        author=user,
        namespace=14,
    ).value
    create_page(
        title="Second Category",
        main_content="",
        author=user,
        namespace=14,
    )
    first_member = create_page(
        title="First Member",
        main_content="",
        author=user,
        properties=properties(["Category:First Category"], title="First Member"),
    ).value
    second_member = create_page(
        title="Second Member",
        main_content="",
        author=user,
        properties=properties(["Category:Second Category"], title="Second Member"),
    ).value

    swap_base_revid = first_category.current_revision_id
    assert swap_base_revid is not None
    move_page(
        page_id=first_category.pk,
        new_title="Second Category",
        author=user,
        base_revid=swap_base_revid,
        conflict_policy="swap",
    )

    first_member.refresh_from_db()
    second_member.refresh_from_db()
    first_revision = first_member.current_revision
    second_revision = second_member.current_revision
    assert first_revision is not None
    assert second_revision is not None
    first_properties = get_revision_state(first_revision)["properties"].as_json()
    second_properties = get_revision_state(second_revision)["properties"].as_json()
    assert first_properties["categories"] == ["Category:Second Category"]
    assert second_properties["categories"] == ["Category:First Category"]


def test_tracking_category_creates_a_marked_binding(user):
    """Template loops add an is_tracking binding from server-managed properties."""
    from apps.property.constants import TRACKING_TEMPLATE_LOOPS

    create_page(title="Track Loop A", namespace=10, main_content="a{{Track Loop B}}", author=user)
    create_page(title="Track Loop B", namespace=10, main_content="b{{Track Loop A}}", author=user)
    page = create_page(
        title="Tracked Page",
        main_content="{{Track Loop A}}",
        author=user,
    ).value

    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision).get("properties")
    assert properties is not None
    stored = properties.as_json()
    assert stored["tracking_categories"] == [TRACKING_TEMPLATE_LOOPS]
    binding = CategoryBinding.objects.get(
        page=page,
        normalized_title=TRACKING_TEMPLATE_LOOPS.casefold(),
        released_at__isnull=True,
    )
    assert binding.is_tracking is True


def test_tracking_category_is_removed_on_the_next_clean_revision(user):
    """A page that stops looping loses its tracking category on its next revision."""
    from apps.property.constants import TRACKING_TEMPLATE_LOOPS

    create_page(title="Clean Loop A", namespace=10, main_content="a{{Clean Loop B}}", author=user)
    create_page(title="Clean Loop B", namespace=10, main_content="b{{Clean Loop A}}", author=user)
    page = create_page(
        title="Recovered Page",
        main_content="{{Clean Loop A}}",
        author=user,
    ).value
    assert page.category_bindings.filter(
        normalized_title=TRACKING_TEMPLATE_LOOPS.casefold(),
        released_at__isnull=True,
    ).exists()

    revid = page.current_revision_id
    assert revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=revid, main="No transclusion now")
    page.refresh_from_db()

    assert not page.category_bindings.filter(
        normalized_title=TRACKING_TEMPLATE_LOOPS.casefold(),
        released_at__isnull=True,
    ).exists()
    released = page.category_bindings.get(
        normalized_title=TRACKING_TEMPLATE_LOOPS.casefold(),
        released_at__isnull=False,
    )
    assert released.is_tracking is True
    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision).get("properties")
    assert properties is not None
    assert "tracking_categories" not in properties.as_json()


def test_rebuild_detects_tracking_flag_drift(user):
    """Check mode counts and rebuild repairs an is_tracking mismatch."""
    from apps.property.constants import TRACKING_TEMPLATE_LOOPS

    create_page(title="Drift A", namespace=10, main_content="a{{Drift B}}", author=user)
    create_page(title="Drift B", namespace=10, main_content="b{{Drift A}}", author=user)
    page = create_page(title="Drifted Tracking", main_content="{{Drift A}}", author=user).value
    key = TRACKING_TEMPLATE_LOOPS.casefold()
    CategoryBinding.objects.filter(page=page, normalized_title=key).update(is_tracking=False)

    check = rebuild_category_bindings(check_only=True)
    assert check.released == 1
    assert check.created == 1

    rebuild_category_bindings()
    binding = CategoryBinding.objects.get(
        page=page,
        normalized_title=key,
        released_at__isnull=True,
    )
    assert binding.is_tracking is True
    assert rebuild_category_bindings(check_only=True).released == 0


def test_client_supplied_tracking_categories_are_stripped(user):
    """Editors cannot forge the server-managed tracking_categories key."""
    page = create_page(
        title="Forger",
        main_content="Clean text",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Forger", "aliases": []},
            "categories": [],
            "tracking_categories": ["Pages with script errors"],
        },
    ).value

    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision).get("properties")
    assert properties is not None
    assert "tracking_categories" not in properties.as_json()
    assert not page.category_bindings.filter(released_at__isnull=True).exists()


def test_system_hidden_category_keys_do_not_need_a_category_page(user):
    """The built-in hidden set covers tracking categories with no page behind them."""
    from apps.core.titles import normalize_title
    from apps.property.constants import (
        TRACKING_SCRIPT_ERRORS,
        is_system_hidden_category,
        system_hidden_category_keys,
    )

    key = normalize_title(TRACKING_SCRIPT_ERRORS, 14).key
    assert is_system_hidden_category(key)
    assert system_hidden_category_keys({key, "ordinary category"}) == {key}
    # No Category: page was created, unlike __HIDDENCAT__ detection.
    assert hidden_category_keys({key}) == set()
