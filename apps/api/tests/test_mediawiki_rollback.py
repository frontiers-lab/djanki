"""MediaWiki ``action=rollback`` adapter tests (ADR 0031)."""

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.core.services.pages import edit_page
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _grant_group(user, name: str = "user"):
    """Add ``user`` to a seeded group so ordinary edits are permitted."""
    user.groups.add(Group.objects.get(name=name))
    return user


def _edited_page(user, target, *, title: str):
    """Create a page then let ``target`` replace its text."""
    page = make_page(title=title, main="Original", author=user)
    revid = page.current_revision_id
    assert revid is not None
    top = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="Vandalised",
    ).value
    return page, top


def test_action_rollback_by_title_returns_the_mediawiki_object(api_client, user):
    """``title`` selects the page and the response carries both revid spellings."""
    target = _grant_group(make_user(username="mw-vandal"))
    page, top = _edited_page(user, target, title="MW Rollback Title")

    response = api_client.post(
        "/api.php",
        {
            "action": "rollback",
            "title": "MW Rollback Title",
            "user": "mw-vandal",
            "token": "unused-mediawiki-token",
        },
        format="json",
    )

    assert response.status_code == 200
    payload = response.data["rollback"]
    assert payload["title"] == "MW Rollback Title"
    assert payload["pageid"] == page.pk
    assert payload["old_revid"] == top.pk
    assert payload["oldrevid"] == top.pk
    assert payload["new_revid"] == payload["newrevid"]
    assert payload["summary"].startswith("Reverted edits by mw-vandal")
    page.refresh_from_db()
    assert page.current_revision_id == payload["new_revid"]


def test_action_rollback_by_pageid_and_summary(api_client, user):
    """``pageid`` is accepted without a title and ``summary`` passes through."""
    target = _grant_group(make_user(username="mw-pageid-vandal"))
    page, _top = _edited_page(user, target, title="MW Rollback Id")

    response = api_client.post(
        "/api.php",
        {
            "action": "rollback",
            "pageid": page.pk,
            "user": "mw-pageid-vandal",
            "summary": "Reverted by test",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["rollback"]["summary"] == "Reverted by test"


def test_action_rollback_rejects_a_top_revision_by_another_user(api_client, user):
    """The adapter surfaces the domain rollback error."""
    target = _grant_group(make_user(username="mw-stale"))
    page = make_page(title="MW Rollback Stale", main="Original", author=target)
    revid = page.current_revision_id
    assert revid is not None
    target_revision = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="Target",
    ).value
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=target_revision.pk,
        main="Later",
    )

    response = api_client.post(
        "/api.php",
        {"action": "rollback", "title": "MW Rollback Stale", "user": "mw-stale"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "rollbackfailed"
    assert response.data["error"]["djanki_code"] == "rollback_error"


def test_action_rollback_parameter_validation(api_client, user):
    """Missing or unknown targets and missing page selectors fail explicitly."""
    target = _grant_group(make_user(username="mw-validation"))
    page, _top = _edited_page(user, target, title="MW Rollback Validation")

    missing_user = api_client.post(
        "/api.php",
        {"action": "rollback", "title": "MW Rollback Validation"},
        format="json",
    )
    missing_page = api_client.post(
        "/api.php",
        {"action": "rollback", "user": "mw-validation"},
        format="json",
    )
    unknown_user = api_client.post(
        "/api.php",
        {"action": "rollback", "title": "MW Rollback Validation", "user": "nobody"},
        format="json",
    )
    unknown_page = api_client.post(
        "/api.php",
        {"action": "rollback", "pageid": 999999, "user": "mw-validation"},
        format="json",
    )
    unsupported = api_client.post(
        "/api.php",
        {
            "action": "rollback",
            "title": "MW Rollback Validation",
            "user": "mw-validation",
            "rvdir": "older",
        },
        format="json",
    )

    assert missing_user.status_code == 200
    assert missing_user.data["error"]["code"] == "badvalue"
    assert "user" in missing_user.data["error"]["details"]
    assert missing_page.status_code == 200
    assert "title" in missing_page.data["error"]["details"]
    assert unknown_user.status_code == 200
    assert "user" in unknown_user.data["error"]["details"]
    assert unknown_page.status_code == 200
    assert unknown_page.data["error"]["code"] == "nosuchpageid"
    assert unsupported.status_code == 200
    assert "unsupported_parameters" in unsupported.data["error"]["details"]
    assert page.pk


def test_action_rollback_requires_permission(plain_user, user):
    """A signed-in editor without core.rollback gets the permission envelope."""
    target = _grant_group(make_user(username="mw-denied"))
    page, _top = _edited_page(user, target, title="MW Rollback Denied")
    client = APIClient()
    client.force_authenticate(user=plain_user)

    response = client.post(
        "/api.php",
        {"action": "rollback", "title": "MW Rollback Denied", "user": "mw-denied"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "permissiondenied"
    assert response.data["error"]["djanki_code"] == "permission_denied"
    assert page.pk


def test_action_rollback_requires_post(api_client, user):
    """Read-only requests cannot trigger a rollback."""
    target = _grant_group(make_user(username="mw-get"))
    page, _top = _edited_page(user, target, title="MW Rollback Get")

    response = api_client.get(
        "/api.php",
        {"action": "rollback", "title": "MW Rollback Get", "user": "mw-get"},
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert page.pk
