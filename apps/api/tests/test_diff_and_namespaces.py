"""Tests for the revision diff and namespace registry endpoints."""

import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


def _edit(api_client, page_id: int, revid: int, payload: dict) -> dict:
    """Apply one edit and return the new revision payload."""
    edited = api_client.post(
        f"/api/v1/pages/{page_id}/edit", {**payload, "base_revid": revid}, format="json"
    )
    assert edited.status_code == 200
    return edited.data


def test_diff_against_explicit_revision(api_client):
    """Text slots produce a unified diff; properties produce a semantic diff."""
    created = api_client.post(
        "/api/v1/pages/",
        {
            "title": "Diff Page",
            "main": "line one\nline two",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Diff Page", "aliases": []},
                "categories": ["Stubs"],
            },
        },
        format="json",
    )
    page_id = created.data["id"]
    first = created.data["current_revision"]

    second = _edit(
        api_client,
        page_id,
        first["revid"],
        {
            "main": "line one\nline two changed",
            "properties": {
                "schema": 1,
                "titles": {"primary": "Diff Page", "aliases": []},
                "categories": [],
            },
        },
    )

    response = api_client.get(f"/api/v1/revisions/{second['revid']}/diff/?against={first['revid']}")
    assert response.status_code == 200
    data = response.data
    assert data["from"]["revid"] == first["revid"]
    assert data["to"]["revid"] == second["revid"]

    main = data["slots"]["main"]
    assert main["kind"] == "text"
    assert "-line two" in main["unified"]
    assert "+line two changed" in main["unified"]

    properties = data["slots"]["properties"]
    assert properties["kind"] == "semantic"
    # The edit kept the key but emptied its value: changed, not removed.
    assert properties["diff"]["changed"] == ["categories"]
    assert properties["diff"]["removed"] == []


def test_diff_defaults_to_parent(api_client):
    """Without ?against= the diff runs against the parent revision."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "Parent Diff", "main": "v1"},
        format="json",
    )
    page_id = created.data["id"]
    first_revid = created.data["current_revision"]["revid"]
    second = _edit(api_client, page_id, first_revid, {"main": "v2"})

    response = api_client.get(f"/api/v1/revisions/{second['revid']}/diff/")
    assert response.status_code == 200
    assert response.data["from"]["revid"] == first_revid
    assert "+v2" in response.data["slots"]["main"]["unified"]


def test_diff_first_revision_has_no_parent(api_client):
    """The first revision reports an empty comparison."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "No Parent", "main": "v1"},
        format="json",
    )
    revid = created.data["current_revision"]["revid"]
    response = api_client.get(f"/api/v1/revisions/{revid}/diff/")
    assert response.status_code == 200
    assert response.data["from"] is None


def test_namespaces_endpoint_respects_the_read_policy():
    """A closed wiki does not disclose its namespace registry anonymously."""
    from rest_framework.test import APIClient

    from apps.core.models.site import SiteConfig

    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save(update_fields=["anonymous_read"])

    assert APIClient().get("/api/v1/namespaces/").status_code == 403


def test_namespaces_endpoint(api_client):
    """The registry is exposed with ids, names, case rules and talk links."""
    response = api_client.get("/api/v1/namespaces/")
    assert response.status_code == 200
    entries = {entry["id"]: entry for entry in response.data["namespaces"]}

    assert entries[0]["name"] == ""
    assert entries[0]["case"] == "first-letter"
    assert entries[14]["name"] == "Category"
    assert entries[14]["talk_namespace_id"] == 15
    assert entries[2]["name"] == "User"
    assert entries[2]["case"] == "case-sensitive"
    assert entries[8]["name"] == "Djanki"
    assert entries[8]["aliases"] == ["MediaWiki"]
    assert entries[9]["name"] == "Djanki talk"
    assert entries[9]["aliases"] == ["MediaWiki talk"]


@override_settings(
    DJANKI_NAMESPACES={
        100: {"name": "Portal", "case": "first-letter"},
        101: {"name": "Portal talk", "case": "case-sensitive"},
    }
)
def test_namespaces_endpoint_includes_configured_namespaces(api_client):
    """Configured namespace definitions are exposed through the public endpoint."""
    response = api_client.get("/api/v1/namespaces/")
    assert response.status_code == 200
    entries = {entry["id"]: entry for entry in response.data["namespaces"]}

    assert entries[100] == {
        "id": 100,
        "name": "Portal",
        "case": "first-letter",
        "aliases": [],
        "talk_namespace_id": 101,
    }
