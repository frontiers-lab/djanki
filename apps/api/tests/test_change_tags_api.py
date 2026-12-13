"""REST API coverage for revision change tags."""

import pytest

from apps.core.services.pages import create_page
from tests.factories import make_revision

pytestmark = pytest.mark.django_db


def test_create_and_edit_expose_tags(api_client):
    """Page write serializers accept tags and revision output returns them."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "REST Tagged", "main": "one", "tags": ["rollback"]},
        format="json",
    )
    assert created.status_code == 201
    assert created.data["current_revision"]["tags"] == ["rollback"]
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]

    edited = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {"base_revid": first_revid, "main": "two", "tags": ["mw-replace"]},
        format="json",
    )
    assert edited.status_code == 200
    assert edited.data["tags"] == ["mw-replace"]

    history = api_client.get(f"/api/v1/pages/{page_id}/revisions/")
    assert history.status_code == 200
    assert history.data["results"][0]["tags"] == ["mw-replace"]
    assert history.data["results"][1]["tags"] == ["rollback"]


def test_unknown_tag_returns_400_and_keeps_the_page_unchanged(api_client):
    """Unknown tags surface as a domain error and abort the write."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "REST Unknown Tag", "main": "one"},
        format="json",
    )
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]

    response = api_client.post(
        f"/api/v1/pages/{page_id}/edit",
        {"base_revid": first_revid, "main": "two", "tags": ["missing-tag"]},
        format="json",
    )
    assert response.status_code == 400
    assert response.data["error"]["code"] == "unknown_tag"
    assert response.data["error"]["details"]["tags"] == ["missing-tag"]

    page = api_client.get(f"/api/v1/pages/{page_id}/")
    assert page.data["current_revision"]["revid"] == first_revid


def test_recent_changes_filters_by_tag(api_client, user):
    """``?tag=`` limits the feed to revisions carrying that tag."""
    tagged = create_page(
        title="REST Tagged Row",
        main_content="body",
        author=user,
        tags=["rollback"],
    ).value
    untagged = create_page(
        title="REST Untagged Row",
        main_content="body",
        author=user,
    ).value

    response = api_client.get("/api/v1/recent-changes/?tag=rollback")
    assert response.status_code == 200
    revids = [row["revid"] for row in response.data["results"]]
    assert tagged.current_revision_id in revids
    assert untagged.current_revision_id not in revids
    assert response.data["results"][0]["tags"] == ["rollback"]


def test_recent_changes_tag_query_budget(api_client, user, django_assert_num_queries):
    """The tagged feed does not issue per-row tag queries."""
    page = create_page(
        title="REST Budget Page",
        main_content="one",
        author=user,
        tags=["rollback"],
    ).value
    # Warm authentication/session state before measuring.
    api_client.get("/api/v1/recent-changes/?tag=rollback")

    with django_assert_num_queries(4):
        first = api_client.get("/api/v1/recent-changes/?tag=rollback")
    assert first.status_code == 200

    for index in range(4):
        make_revision(page, main=f"version {index}", tags=["rollback"])
    with django_assert_num_queries(4):
        second = api_client.get("/api/v1/recent-changes/?tag=rollback")
    assert second.status_code == 200
    assert len(second.data["results"]) >= 5
