"""Browser tests for CodeEditor-style CSS, JavaScript and JSON pages (ADR 0074)."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth.models import Permission
from django.test import Client

from apps.core.constants import SlotRole
from apps.core.services.revisions import get_revision_state
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _main(page):
    """Return the page's current main slot, asserting a revision exists."""
    assert page.current_revision is not None
    return get_revision_state(page.current_revision)[SlotRole.MAIN]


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


def test_code_page_renders_escaped_source_with_model_label(user):
    """CSS source becomes escaped pre/code, never executing embedded markup."""
    make_page(
        title="Site CSS",
        main="body { color: red; }\n/* <script>alert(1)</script> */",
        author=user,
        content_model="css",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Site_CSS")
    body = response.content.decode()

    assert response.status_code == 200
    assert 'data-content-model="css"' in body
    assert '<p class="code-view__model">CSS</p>' in body
    assert '<code class="language-css">' in body
    assert "body { color: red; }" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body


def test_json_page_renders_as_source_not_prose(user):
    """JSON is escaped and labelled instead of being parsed as wikitext."""
    make_page(
        title="Structured",
        main='{"answer": 42, "link": "[[Page]]"}',
        author=user,
        content_model="json",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Structured")
    body = response.content.decode()

    assert response.status_code == 200
    assert '<p class="code-view__model">JSON</p>' in body
    assert "&quot;answer&quot;:42" in body
    assert '<a href="/wiki/Page">' not in body


def test_create_view_offers_code_models_only_with_the_right():
    """The model selector exposes CSS/JS/JSON only to permitted editors."""
    allowed = make_user(username="interface-editor", superuser=True)
    limited = make_user(username="plain-editor")
    _grant(limited, "core.edit_page")

    allowed_client = Client()
    allowed_client.force_login(allowed)
    limited_client = Client()
    limited_client.force_login(limited)

    allowed_body = allowed_client.get("/new/").content.decode()
    limited_body = limited_client.get("/new/").content.decode()

    assert 'value="css"' in allowed_body
    assert 'value="json"' in allowed_body
    assert 'value="css"' not in limited_body
    assert 'value="markdown"' in limited_body


def test_create_view_redirects_with_the_selected_model(user):
    """``/new/`` carries the chosen model to the missing-page editor."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/new/",
        {"title": "New Styles", "content_model": "css"},
    )

    assert response.status_code == 302
    assert "/edit/New%20Styles" in response["Location"]
    assert "model=css" in response["Location"]


def test_missing_edit_view_creates_a_css_page(user):
    """The editor creates a CSS page from a plain POST and stores it verbatim."""
    client = Client()
    client.force_login(user)
    source = "body {\n  color: rebeccapurple;\n}\n"

    response = client.post(
        "/edit/New_Styles",
        {"main": source, "base_revid": 0, "content_model": "css", "comment": "create"},
    )

    assert response.status_code == 302
    page = _page_at("New Styles")
    main = get_revision_state(page.current_revision)[SlotRole.MAIN]
    assert main.content_model == "css"
    assert main.text == source


def test_edit_form_shows_the_model_badge_and_hides_markdown_tools(user):
    """A JSON page's editor shows a model badge and no Markdown formatting tools."""
    page = make_page(
        title="Editor JSON",
        main='{"a": 1}',
        author=user,
        content_model="json",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/edit/Editor_JSON")
    body = response.content.decode()

    assert response.status_code == 200
    assert 'data-content-model="json"' in body
    assert "editor-model-badge" in body
    assert ">JSON</span>" in body
    assert 'data-md="bold"' not in body
    assert page.current_revision_id is not None


def test_invalid_json_edit_is_rejected_and_preserves_the_source(user):
    """Invalid JSON is rejected before saving; the posted source stays in the form."""
    page = make_page(
        title="Broken Edit",
        main='{"a": 1}',
        author=user,
        content_model="json",
    )
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Broken_Edit",
        {"main": '{"a": }', "base_revid": page.current_revision_id},
    )
    body = response.content.decode()

    assert response.status_code == 400
    assert "valid JSON" in body
    assert "&quot;a&quot;: }" in body
    page.refresh_from_db()
    assert _main(page).text == '{"a":1}'


def test_existing_page_cannot_change_its_content_model(user):
    """Posting a different model to an existing page is a clear validation error."""
    page = make_page(title="Fixed Model", main="prose", author=user, content_model="markdown")
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Fixed_Model",
        {
            "main": "body {}",
            "base_revid": page.current_revision_id,
            "content_model": "css",
        },
    )

    assert response.status_code == 400
    assert "cannot be changed" in response.content.decode()
    page.refresh_from_db()
    assert _main(page).text == "prose"


def test_code_preview_is_escaped(user):
    """The preview endpoint returns escaped source for a code page."""
    make_page(
        title="Preview CSS",
        main="body {}",
        author=user,
        content_model="css",
    )
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Preview_CSS/preview",
        {"main": "body { content: '<b>'; }"},
    )

    payload = json.loads(response.content)
    assert response.status_code == 200
    assert "&lt;b&gt;" in payload["html"]
    assert "<b>" not in payload["html"]
    assert payload["media"] == {}


def _page_at(title: str):
    """Return the page whose current primary title is ``title``."""
    from apps.core.services.titles import resolve_title

    return resolve_title(title).page
