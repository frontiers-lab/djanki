"""MediaWiki Action API protocol compatibility tests (ADR 0045)."""

from __future__ import annotations

from datetime import datetime

import pytest
from rest_framework.test import APIClient

from apps.core.services.pages import create_page, edit_page

pytestmark = pytest.mark.django_db


def _row(page, response):
    """Return the queried page payload keyed by its id."""
    return response.data["query"]["pages"][str(page.pk)]


def test_parse_formatversion_two_returns_plain_text(api_client, user):
    """``action=parse`` returns a plain string under formatversion=2."""
    page = create_page(
        title="Protocol Parse",
        main_content="Hello [[World]]",
        author=user,
        content_model="wikitext",
    ).value

    v1 = api_client.get("/api.php", {"action": "parse", "page": "Protocol Parse"})
    v2 = api_client.get(
        "/api.php",
        {"action": "parse", "page": "Protocol Parse", "formatversion": 2},
    )

    assert v1.status_code == 200
    assert isinstance(v1.data["parse"]["text"], dict)
    assert isinstance(v1.data["parse"]["text"]["*"], str)
    assert v2.status_code == 200
    assert isinstance(v2.data["parse"]["text"], str)
    assert v2.data["parse"]["pageid"] == page.pk
    assert v2.data["parse"]["revid"] == page.current_revision_id
    assert v2.data["parse"]["title"] == "Protocol Parse"


def test_revisions_formatversion_two_uses_content_keys(api_client, user):
    """``prop=revisions`` uses ``content``/``contentmodel`` instead of ``"*"`` in v2."""
    page = create_page(
        title="Protocol Revisions",
        main_content="Body text",
        author=user,
        content_model="wikitext",
    ).value
    params = {
        "action": "query",
        "title": "Protocol Revisions",
        "prop": "revisions",
        "rvprop": "ids|content",
    }

    v1 = api_client.get("/api.php", params)
    v2 = api_client.get("/api.php", {**params, "formatversion": 2})

    row_v1 = _row(page, v1)["revisions"][0]
    row_v2 = _row(page, v2)["revisions"][0]
    assert row_v1["*"] == "Body text"
    assert "content" not in row_v1
    assert row_v2["content"] == "Body text"
    assert row_v2["contentmodel"] == "wikitext"
    assert "*" not in row_v2


def test_invalid_formatversion_is_a_badvalue(api_client):
    """Only formatversion 1 and 2 are accepted."""
    response = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "formatversion": 3},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert response.data["error"]["djanki_code"] == "validation_error"
    assert "formatversion" in response.data["error"]["details"]


def test_action_api_validation_error_uses_mediawiki_envelope(api_client):
    """Validation failures use code/info/details and HTTP 200."""
    response = api_client.get("/api.php", {"action": "parse"})

    assert response.status_code == 200
    error = response.data["error"]
    assert error["code"] == "badvalue"
    assert error["info"]
    assert "page" in error["details"]
    assert error["djanki_code"] == "validation_error"


def test_action_api_permission_error_uses_mediawiki_envelope(api_client, user, plain_user):
    """Permission failures use ``permissiondenied`` and HTTP 200."""
    create_page(title="Protocol Denied", main_content="Text", author=user)
    client = APIClient()
    client.force_authenticate(user=plain_user)

    response = client.post(
        "/api.php",
        {"action": "delete", "title": "Protocol Denied"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "permissiondenied"
    assert response.data["error"]["djanki_code"] == "permission_denied"


def test_action_api_conflict_error_uses_mediawiki_envelope(api_client, user):
    """A stale ``baserevid`` maps ``edit_conflict`` to ``editconflict``."""
    page = create_page(
        title="Protocol Conflict",
        main_content="Base",
        author=user,
        content_model="wikitext",
    ).value
    stale_revid = page.current_revision_id
    assert stale_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=stale_revid, main="Newer")

    response = api_client.post(
        "/api.php",
        {
            "action": "edit",
            "title": "Protocol Conflict",
            "text": "Stale edit",
            "baserevid": stale_revid,
        },
        format="json",
    )

    assert response.status_code == 200
    error = response.data["error"]
    assert error["code"] == "editconflict"
    assert error["djanki_code"] == "edit_conflict"
    assert error["info"]


def test_action_api_not_found_maps_to_missingtitle(api_client):
    """A missing title uses MediaWiki's ``missingtitle`` code."""
    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "Protocol Missing Page"},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "missingtitle"
    assert response.data["error"]["djanki_code"] == "page_not_found"


def test_maxlag_is_a_typed_compatibility_no_op(api_client):
    """``maxlag`` accepts an integer and never invents replica lag."""
    accepted = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "maxlag": 5},
    )
    rejected = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "maxlag": "soon"},
    )

    assert accepted.status_code == 200
    assert "query" in accepted.data
    assert rejected.status_code == 200
    assert rejected.data["error"]["code"] == "badvalue"
    assert "maxlag" in rejected.data["error"]["details"]


def test_assert_user_requires_an_authenticated_user():
    """``assert=user`` fails for anonymous callers."""
    response = APIClient().get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assert": "user"},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "assertuserfailed"


def test_assert_anon_allows_anonymous_and_rejects_signed_in(api_client):
    """``assert=anon`` succeeds anonymously and fails for a session."""
    anonymous = APIClient().get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assert": "anon"},
    )
    signed_in = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assert": "anon"},
    )

    assert anonymous.status_code == 200
    assert "query" in anonymous.data
    assert signed_in.status_code == 200
    assert signed_in.data["error"]["code"] == "assertanonfailed"


def test_assert_bot_requires_the_bot_right(api_client, plain_user):
    """``assert=bot`` checks Djanki's ``user.bot`` right."""
    not_a_bot = APIClient()
    not_a_bot.force_authenticate(user=plain_user)
    rejected = not_a_bot.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assert": "bot"},
    )
    allowed = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assert": "bot"},
    )

    assert rejected.status_code == 200
    assert rejected.data["error"]["code"] == "assertbotfailed"
    assert allowed.status_code == 200
    assert "query" in allowed.data


def test_assertuser_matches_the_authenticated_name(api_client):
    """``assertuser`` implies a user assertion and checks the name."""
    matched = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assertuser": "alice"},
    )
    mismatched = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assertuser": "bob"},
    )
    anonymous = APIClient().get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "assertuser": "alice"},
    )

    assert matched.status_code == 200
    assert "query" in matched.data
    assert mismatched.status_code == 200
    assert mismatched.data["error"]["code"] == "assertnameduserfailed"
    assert anonymous.status_code == 200
    assert anonymous.data["error"]["code"] == "assertuserfailed"


def test_requestid_and_curtimestamp_are_echoed(api_client):
    """``requestid`` and ``curtimestamp`` appear at the response top level."""
    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "meta": "siteinfo",
            "requestid": "req-123",
            "curtimestamp": "1",
        },
    )

    assert response.status_code == 200
    assert response.data["requestid"] == "req-123"
    assert "curtimestamp" in response.data
    datetime.fromisoformat(response.data["curtimestamp"].replace("Z", "+00:00"))


def test_requestid_is_length_and_charset_validated(api_client):
    """An over-long request id is rejected with ``badvalue``."""
    response = api_client.get(
        "/api.php",
        {"action": "query", "meta": "siteinfo", "requestid": "x" * 256},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "requestid" in response.data["error"]["details"]


def test_rest_error_envelope_is_unchanged(api_client):
    """REST ``/api/v1/`` keeps the Djanki error envelope."""
    response = api_client.post("/api/v1/pages/", {"main": "No title"}, format="json")

    assert response.status_code == 400
    assert response.data["error"]["code"] == "validation_error"
    assert "message" in response.data["error"]
    assert "info" not in response.data["error"]
