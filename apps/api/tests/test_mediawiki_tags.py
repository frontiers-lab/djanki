"""MediaWiki adapter coverage for ``action=query&list=tags`` (ADR 0034)."""

import pytest
from rest_framework.test import APIClient

from apps.core.services.pages import create_page
from apps.core.services.tags import define_change_tag, set_change_tag_active
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_list_tags_defaults_to_names(api_client, user):
    """``list=tags`` returns registry names and most built-ins by default."""
    define_change_tag(name="mw-tags-one", display_name="One", actor=user)
    response = api_client.get("/api.php", {"action": "query", "list": "tags"})
    assert response.status_code == 200
    names = {row["name"] for row in response.data["query"]["tags"]}
    assert "mw-tags-one" in names
    assert "rollback" in names
    # Only the default ``name`` property is emitted.
    assert set(response.data["query"]["tags"][0]) == {"name"}


def test_list_tags_emits_requested_props_and_usage(api_client, user):
    """``tgprop`` selects fields and ``count`` reflects revision applications."""
    define_change_tag(
        name="mw-tags-full",
        display_name="Full",
        description="All fields",
        actor=user,
    )
    create_page(
        title="MW Tag Count",
        main_content="body",
        author=user,
        tags=["mw-tags-full"],
    )
    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "tags",
            "tgtag": "mw-tags-full",
            "tgprop": "name|displayname|description|active|defined|count",
        },
    )
    assert response.status_code == 200
    rows = response.data["query"]["tags"]
    assert len(rows) == 1
    row = rows[0]
    assert row["name"] == "mw-tags-full"
    assert row["displayname"] == "Full"
    assert row["description"] == "All fields"
    assert row["active"] is True
    assert row["definedby"] == user.username
    assert row["defined"]
    assert row["count"] == 1

    set_change_tag_active(name="mw-tags-full", active=False, actor=user)
    inactive = api_client.get(
        "/api.php",
        {"action": "query", "list": "tags", "tgtag": "mw-tags-full", "tgprop": "active"},
    )
    assert inactive.data["query"]["tags"] == [{"active": False}]


def test_list_tags_filters_repeated_and_pipe_separated(api_client, user):
    """Repeated ``tgtag`` values and pipe-separated values are both accepted."""
    for name in ("mw-multi-a", "mw-multi-b", "mw-multi-c"):
        define_change_tag(name=name, actor=user)

    repeated = api_client.get(
        "/api.php",
        [
            ("action", "query"),
            ("list", "tags"),
            ("tgprop", "name"),
            ("tgtag", "mw-multi-a"),
            ("tgtag", "mw-multi-b"),
        ],
    )
    assert repeated.status_code == 200
    assert {row["name"] for row in repeated.data["query"]["tags"]} == {
        "mw-multi-a",
        "mw-multi-b",
    }

    piped = api_client.get(
        "/api.php",
        {"action": "query", "list": "tags", "tgprop": "name", "tgtag": "mw-multi-c"},
    )
    assert {row["name"] for row in piped.data["query"]["tags"]} == {"mw-multi-c"}


def test_list_tags_continuation(api_client, user):
    """A full page emits ``tgcontinue`` and the next request resumes the scan."""
    for name in ("mw-page-a", "mw-page-b", "mw-page-c"):
        define_change_tag(name=name, actor=user)

    first = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "tags",
            "tgprop": "name",
            "tgtag": "mw-page-a|mw-page-b|mw-page-c",
            "tglimit": 2,
        },
    )
    assert first.status_code == 200
    assert [row["name"] for row in first.data["query"]["tags"]] == ["mw-page-a", "mw-page-b"]
    assert first.data["continue"]["tgcontinue"] == 2
    assert first.data["continue"]["continue"] == "||"

    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "tags",
            "tgprop": "name",
            "tgtag": "mw-page-a|mw-page-b|mw-page-c",
            "tglimit": 2,
            "tgcontinue": 2,
        },
    )
    assert second.status_code == 200
    assert [row["name"] for row in second.data["query"]["tags"]] == ["mw-page-c"]
    assert "continue" not in second.data


def test_list_tags_rejects_unknown_prop(api_client):
    """Unknown ``tgprop`` values are an explicit validation error."""
    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "tags", "tgprop": "name|nope"},
    )
    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert response.data["error"]["djanki_code"] == "validation_error"
    assert response.data["error"]["details"]["tgprop"] == ["nope"]


def test_list_tags_requires_read():
    """An account without the read right cannot enumerate tags."""
    user = make_user(username="mw-no-read")
    client = APIClient()
    client.force_authenticate(user=user)
    response = client.get("/api.php", {"action": "query", "list": "tags"})
    assert response.status_code == 200
    assert response.data["error"]["code"] == "permissiondenied"
    assert response.data["error"]["djanki_code"] == "permission_denied"
