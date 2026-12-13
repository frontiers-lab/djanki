"""Tests for the category member endpoints."""

import pytest

pytestmark = pytest.mark.django_db


def _create_page_with_category(api_client, title: str, category: str) -> int:
    """Create one page carrying a category and return its id."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": title,
            "main": "Hello",
            "properties": {
                "schema": 1,
                "titles": {"primary": title, "aliases": []},
                "categories": [category],
            },
        },
        format="json",
    )
    assert created.status_code == 201
    return created.data["id"]


def test_category_members_listing(api_client):
    """Active members are listed with their page and binding metadata."""
    first = _create_page_with_category(api_client, "Member One", "People")
    second = _create_page_with_category(api_client, "Member Two", "People")

    response = api_client.get("/api/v1/categories/members/?title=People")
    assert response.status_code == 200
    page_ids = {row["page_id"] for row in response.data["results"]}
    assert page_ids == {first, second}
    row = response.data["results"][0]
    assert row["title"] == "People"
    assert row["page_title"] in {"Member One", "Member Two"}


def test_category_members_expose_sort_keys_in_order(api_client):
    """Member rows carry effective sort keys and are ordered by them."""
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Sorted Second",
            "main": "B",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Sorted Second", "aliases": []},
                "categories": [{"title": "Sorted", "sort_key": "2"}],
            },
        },
        format="json",
    )
    api_client.post(
        "/api/v1/pages/",
        {
            "title": "Sorted First",
            "main": "A",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Sorted First", "aliases": []},
                "categories": [{"title": "Sorted", "sort_key": "1"}],
            },
        },
        format="json",
    )

    response = api_client.get("/api/v1/categories/members/?title=Sorted")

    assert response.status_code == 200
    assert [row["sort_key"] for row in response.data["results"]] == ["1", "2"]


def test_category_bindings_expose_sort_keys(api_client):
    """Binding history rows keep the sort key recorded on the binding."""
    _create_page_with_category(api_client, "History Sort", "Sort History")

    response = api_client.get("/api/v1/categories/bindings/?title=Sort History")

    assert response.status_code == 200
    assert response.data["results"][0]["sort_key"] == "History Sort"


def test_page_payload_hides_tracking_categories(api_client):
    """The REST page payload omits server-managed tracking category bindings."""
    from apps.core.models.revision import Revision
    from apps.core.namespaces import CATEGORY
    from apps.core.titles import normalize_title
    from apps.property.constants import TRACKING_SCRIPT_ERRORS
    from apps.property.models import CategoryBinding

    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Tracking REST Page",
            "main": "Body",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Tracking REST Page", "aliases": []},
                "categories": ["Visible REST Category"],
            },
        },
        format="json",
    )
    page_id = created.data["id"]
    revision = Revision.objects.get(pk=created.data["current_revision"]["revid"])
    normalized = normalize_title(TRACKING_SCRIPT_ERRORS, CATEGORY)
    CategoryBinding.objects.create(
        page_id=page_id,
        namespace=CATEGORY,
        display_title=TRACKING_SCRIPT_ERRORS,
        normalized_title=normalized.key,
        sort_key="Tracking REST Page",
        is_tracking=True,
        created_revision=revision,
    )

    response = api_client.get(f"/api/v1/pages/{page_id}/")

    assert response.status_code == 200
    assert response.data["categories"] == ["Category:Visible REST Category"]


def test_category_members_hide_deleted_pages(api_client):
    """Deleting a member page removes it from the default listing."""
    page_id = _create_page_with_category(api_client, "Doomed Member", "Vanished")
    revid = api_client.get(f"/api/v1/pages/{page_id}/").data["current_revision"]["revid"]
    deleted = api_client.delete(
        f"/api/v1/pages/{page_id}/",
        {"base_revid": revid},
        format="json",
    )
    assert deleted.status_code == 204

    response = api_client.get("/api/v1/categories/members/?title=Vanished")
    assert response.data["results"] == []


def test_category_bindings_history(api_client):
    """Released memberships remain queryable in the history endpoint."""
    page_id = _create_page_with_category(api_client, "History Member", "Tracked")
    revid = api_client.get(f"/api/v1/pages/{page_id}/").data["current_revision"]["revid"]
    api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {
            "base_revid": revid,
            "properties": {
                "schema": 1,
                "titles": {"primary": "History Member", "aliases": []},
                "categories": [],
            },
        },
        format="json",
    )

    response = api_client.get("/api/v1/categories/bindings/?title=Tracked")
    assert response.status_code == 200
    rows = response.data["results"]
    # The membership was released in place: one historical row, no longer active.
    assert len(rows) == 1
    assert rows[0]["is_active"] is False
    assert rows[0]["released_at"] is not None


def _reader_client():
    """Return an API client for a reader who may read but holds no admin rights."""
    from django.contrib.auth.models import Group
    from rest_framework.test import APIClient

    from tests.factories import make_user

    reader = make_user(username="category-reader")
    reader.groups.add(Group.objects.get(name="user"))
    client = APIClient()
    client.force_authenticate(reader)
    return client


def test_category_bindings_hide_suppressed_pages_from_readers():
    """Binding history does not leak a page-level suppressed member title."""
    from tests.factories import make_page, make_user

    author = make_user(username="category-author", superuser=True, is_staff=True)
    page = make_page(title="Suppressed Member", author=author, categories=["Hidden Cat"])
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])

    response = _reader_client().get("/api/v1/categories/bindings/?title=Hidden Cat")

    assert response.status_code == 200
    assert response.data["results"] == []


def test_category_bindings_hide_deleted_pages_from_readers():
    """Binding history does not leak a deleted member title to ordinary readers."""
    from apps.core.services.pages import delete_page
    from tests.factories import make_page, make_user

    author = make_user(username="category-deleter", superuser=True, is_staff=True)
    page = make_page(title="Deleted Member", author=author, categories=["Gone Cat"])
    assert page.current_revision_id is not None
    delete_page(
        page_id=page.pk,
        author=author,
        base_revid=page.current_revision_id,
        reason="test",
    )

    response = _reader_client().get("/api/v1/categories/bindings/?title=Gone Cat")

    assert response.status_code == 200
    assert response.data["results"] == []


def test_category_listing_lists_categories_with_member_counts(api_client):
    """The category index exposes active categories and their member counts."""
    _create_page_with_category(api_client, "Index One", "Index Category")
    _create_page_with_category(api_client, "Index Two", "Index Category")
    _create_page_with_category(api_client, "Other Member", "Other Category")

    response = api_client.get("/api/v1/categories/")

    assert response.status_code == 200
    rows = {row["title"]: row for row in response.data["results"]}
    assert rows["Index Category"]["members"] == 2
    assert rows["Other Category"]["members"] == 1
    assert rows["Index Category"]["normalized_title"] == "index category"
