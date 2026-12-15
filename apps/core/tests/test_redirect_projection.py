"""Redirect pointers must match the effective properties slot."""

import pytest

from apps.core.exceptions import ContentValidationError
from apps.core.services.pages import create_page, edit_page
from apps.core.services.revisions import get_revision_state
from common.hooks import hook_registry

pytestmark = pytest.mark.django_db


def test_redirect_tracks_transformed_properties_on_create_and_edit(user, page):
    """A filter can add a redirect on create and remove it on edit."""

    def toggle_redirect(value, **_):
        props = value["properties"]
        props["redirect"] = None if props.get("redirect") else {"target_page_id": page.pk}
        return value

    hook_registry.register("revision.before_create", "test.redirect", toggle_redirect)
    try:
        source = create_page(title="Redirect", main_content="Body", author=user).value
        current = source.current_revision
        assert current is not None
        state = get_revision_state(current)
        assert state["properties"].as_json()["redirect"]["target_page_id"] == page.pk
        assert source.redirect_target_id == page.pk

        revision = edit_page(
            page_id=source.pk, base_revid=current.pk, main="Updated", author=user
        ).value
        source.refresh_from_db()
        assert get_revision_state(revision)["properties"].as_json()["redirect"] is None
        assert source.redirect_target_id is None
    finally:
        hook_registry.unregister("revision.before_create", "test.redirect")


def test_invalid_transformed_redirect_rolls_back_edit(user, page):
    """The usual self-redirect validation applies to the effective draft too."""
    original = page.current_revision_id

    def self_redirect(value, **_):
        value["properties"]["redirect"] = {"target_page_id": page.pk}
        return value

    hook_registry.register("revision.before_create", "test.self_redirect", self_redirect)
    try:
        with pytest.raises(ContentValidationError, match="itself"):
            edit_page(page_id=page.pk, base_revid=original, main="Updated", author=user)
    finally:
        hook_registry.unregister("revision.before_create", "test.self_redirect")
    page.refresh_from_db()
    assert page.current_revision_id == original
    assert page.redirect_target_id is None
