"""Tests for CSS, JavaScript and JSON main-slot content models (ADR 0074)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission

from apps.core.constants import SlotRole
from apps.core.exceptions import ContentValidationError, PermissionDenied
from apps.core.services.pages import create_page, edit_page
from apps.core.services.revisions import get_revision_state
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _main(page):
    """Return the page's current main slot, asserting a revision exists."""
    assert page.current_revision is not None
    return get_revision_state(page.current_revision)[SlotRole.MAIN]


def _base_revid(page) -> int:
    """Return the page's current revision id, asserting it exists."""
    assert page.current_revision_id is not None
    return page.current_revision_id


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


def test_json_main_slot_is_validated_and_canonicalized(user):
    """A JSON main slot parses the editor string and stores canonical JSON text."""
    page = create_page(
        title="Structured Data",
        main_content='{"b": 2, "a": 1}',
        author=user,
        content_model="json",
    ).value

    main = _main(page)
    assert main.content_model == "json"
    assert main.data == '{"a":1,"b":2}'
    assert main.as_json() == {"a": 1, "b": 2}


def test_invalid_json_main_slot_is_rejected_without_writing(user):
    """An invalid JSON document fails validation and creates no page."""
    from apps.core.models.page import Page

    with pytest.raises(ContentValidationError):
        create_page(
            title="Broken Data",
            main_content='{"a": }',
            author=user,
            content_model="json",
        )

    assert Page.objects.count() == 0


@pytest.mark.parametrize(
    ("content_model", "source"),
    [
        ("css", "body { color: red; }\n/* keep spacing */"),
        ("js", "window.ready = true;\nif (x < 1) { run(); }"),
    ],
)
def test_css_and_js_are_stored_verbatim_and_round_trip(user, content_model, source):
    """Code models store exactly the submitted text and accept later edits."""
    page = create_page(
        title=f"Code {content_model}",
        main_content=source,
        author=user,
        content_model=content_model,
    ).value

    main = _main(page)
    assert main.content_model == content_model
    assert main.text == source

    updated = f"{source}\n/* second revision */"
    revision = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=_base_revid(page),
        main=updated,
    ).value
    assert get_revision_state(revision)[SlotRole.MAIN].text == updated


def test_editing_a_json_page_validates_the_new_document(user):
    """Editing a JSON page parses the editor source and canonicalizes it."""
    page = create_page(
        title="Editable JSON",
        main_content='{"a": 1}',
        author=user,
        content_model="json",
    ).value

    revision = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=_base_revid(page),
        main='{"a": 1, "b": [2, 3]}',
    ).value
    assert get_revision_state(revision)[SlotRole.MAIN].text == '{"a":1,"b":[2,3]}'

    with pytest.raises(ContentValidationError):
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=revision.pk,
            main="not json",
        )


def test_model_change_is_rejected_with_a_clear_error(user):
    """A page keeps the main model chosen at creation."""
    page = make_page(title="Fixed Model", main="prose", author=user, content_model="markdown")

    with pytest.raises(ContentValidationError, match="cannot be changed"):
        edit_page(
            page_id=page.pk,
            author=user,
            base_revid=_base_revid(page),
            main="body { color: red; }",
            content_model="css",
        )


def test_creating_a_code_page_requires_the_content_model_right():
    """CSS/JS/JSON selection needs ``core.edit_content_model``; edits do not."""
    editor = make_user(username="code-editor")
    _grant(editor, "core.edit_page")

    with pytest.raises(PermissionDenied):
        create_page(
            title="Denied CSS",
            main_content="body {}",
            author=editor,
            content_model="css",
        )

    _grant(editor, "core.edit_content_model")
    page = create_page(
        title="Allowed CSS",
        main_content="body {}",
        author=editor,
        content_model="css",
    ).value

    # A second editor with only the ordinary edit right may edit the existing code.
    other = make_user(username="code-maintainer")
    _grant(other, "core.edit_page")
    revision = edit_page(
        page_id=page.pk,
        author=other,
        base_revid=_base_revid(page),
        main="body { color: blue; }",
    ).value
    assert get_revision_state(revision)[SlotRole.MAIN].text == "body { color: blue; }"


def test_unknown_main_model_is_rejected(user):
    """Models outside the supported set fail before anything is written."""
    with pytest.raises(ContentValidationError, match="Unsupported main content model"):
        create_page(
            title="Unknown Model",
            main_content="text",
            author=user,
            content_model="yaml",
        )
