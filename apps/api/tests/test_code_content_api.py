"""REST and MediaWiki coverage for CSS, JS and JSON main slots (ADR 0074)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient

from apps.core.constants import SlotRole
from apps.core.services.pages import create_page
from apps.core.services.revisions import get_revision_state
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _grant(user, *labels: str) -> None:
    """Give ``user`` the named ``app.codename`` permissions directly."""
    for label in labels:
        app_label, codename = label.split(".", 1)
        user.user_permissions.add(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    for attribute in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, attribute):
            delattr(user, attribute)


def _main(page):
    """Return the page's current main-slot content."""
    return get_revision_state(page.current_revision)[SlotRole.MAIN]


def test_rest_create_and_edit_css_page(api_client, user):
    """REST accepts CSS, stores it verbatim and edits keep the model."""
    response = api_client.post(
        "/api/v1/pages/",
        {
            "title": "REST Styles",
            "main": "body { margin: 0; }",
            "content_model": "css",
        },
        format="json",
    )

    assert response.status_code == 201
    from apps.core.models.page import Page

    page = Page.objects.get(pk=response.data["id"])
    assert _main(page).content_model == "css"
    assert _main(page).text == "body { margin: 0; }"

    edited = api_client.post(
        f"/api/v1/pages/{page.pk}/edit",
        {"base_revid": page.current_revision_id, "main": "body { margin: 1px; }"},
        format="json",
    )
    assert edited.status_code == 200
    page.refresh_from_db()
    assert _main(page).text == "body { margin: 1px; }"


def test_rest_create_json_validates_and_canonicalizes(api_client, user):
    """A JSON main slot must parse; a valid document is stored canonically."""
    response = api_client.post(
        "/api/v1/pages/",
        {
            "title": "REST JSON",
            "main": '{"b": 2, "a": 1}',
            "content_model": "json",
        },
        format="json",
    )
    assert response.status_code == 201

    from apps.core.models.page import Page

    page = Page.objects.get(pk=response.data["id"])
    assert _main(page).text == '{"a":1,"b":2}'

    invalid = api_client.post(
        "/api/v1/pages/",
        {"title": "REST Broken JSON", "main": "{", "content_model": "json"},
        format="json",
    )
    assert invalid.status_code == 400


def test_rest_rejects_an_unknown_content_model(api_client):
    """Serializers reject models outside the supported set."""
    response = api_client.post(
        "/api/v1/pages/",
        {"title": "REST YAML", "main": "a: 1", "content_model": "yaml"},
        format="json",
    )
    assert response.status_code == 400


def test_rest_edit_rejects_a_model_change(api_client, user):
    """Editing cannot change an existing page's main model."""
    page = create_page(
        title="REST Fixed Model",
        main_content="prose",
        author=user,
        content_model="markdown",
    ).value

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/edit",
        {
            "base_revid": page.current_revision_id,
            "main": "body {}",
            "content_model": "css",
        },
        format="json",
    )

    assert response.status_code == 400
    page.refresh_from_db()
    assert _main(page).text == "prose"


def test_rest_code_model_selection_requires_the_right():
    """A REST caller with only edit rights cannot create a CSS page."""
    editor = make_user(username="rest-code-editor")
    _grant(editor, "core.edit_page")
    client = APIClient()
    client.force_authenticate(user=editor)

    denied = client.post(
        "/api/v1/pages/",
        {"title": "REST Denied CSS", "main": "body {}", "content_model": "css"},
        format="json",
    )
    assert denied.status_code == 403

    _grant(editor, "core.edit_content_model")
    allowed = client.post(
        "/api/v1/pages/",
        {"title": "REST Allowed CSS", "main": "body {}", "content_model": "css"},
        format="json",
    )
    assert allowed.status_code == 201


def test_mediawiki_revisions_report_the_content_model(api_client, user):
    """``prop=revisions`` exposes ``contentmodel`` in both format versions."""
    page = create_page(
        title="Protocol Code Model",
        main_content="body { color: red; }",
        author=user,
        content_model="css",
    ).value
    params = {
        "action": "query",
        "title": "Protocol Code Model",
        "prop": "revisions",
        "rvprop": "ids|content",
    }

    v1 = api_client.get("/api.php", params)
    v2 = api_client.get("/api.php", {**params, "formatversion": 2})

    row_v1 = v1.data["query"]["pages"][str(page.pk)]["revisions"][0]
    row_v2 = v2.data["query"]["pages"][str(page.pk)]["revisions"][0]
    assert row_v1["contentmodel"] == "css"
    assert row_v1["*"] == "body { color: red; }"
    assert row_v2["contentmodel"] == "css"
    assert row_v2["content"] == "body { color: red; }"
