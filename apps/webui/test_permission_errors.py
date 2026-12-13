"""Friendly browser error pages for permission, block, protection and missing pages."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Permission
from django.test import Client

from apps.core.services.pages import create_page
from apps.core.services.protection import protect_page
from apps.user.services.blocks import block_ip, block_user
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _editor(username: str = "friendly-editor"):
    """Return a signed-in account that only holds the page-edit permission."""
    editor = make_user(username=username)
    editor.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="edit_page")
    )
    return editor


def test_anonymous_edit_denial_is_html_with_sign_in():
    """Anonymous writers get the shared page and a sign-in link, not bare text."""
    response = Client().get("/edit/Missing%20Page")

    assert response.status_code == 403
    html = response.content.decode()
    assert "Sign in to continue" in html
    assert "/login/?" in html
    assert "next=" in html
    assert "Missing Page" in html


def test_signed_in_permission_denial_names_the_action(plain_user, user):
    """A signed-in reader without edit rights sees the action and no sign-in CTA."""
    make_page(title="Permission Denied Page", author=user)
    client = Client()
    client.force_login(plain_user)

    response = client.get("/edit/Permission_Denied_Page")

    assert response.status_code == 403
    html = response.content.decode()
    assert "You do not have permission to edit this page." in html
    assert "edit" in html
    assert "Permission Denied Page" in html
    assert "Sign in to continue" not in html


def test_block_page_shows_reason_and_unblock_link(user):
    """A block explanation carries the stored reason and the target's talk page."""
    target = make_user(username="blocked-editor")
    make_page(title="Blocked Edit", author=user)
    block_user(target=target, blocked_by=user, reason="Repeated vandalism")
    client = Client()
    client.force_login(target)

    response = client.get("/edit/Blocked_Edit")

    assert response.status_code == 403
    html = response.content.decode()
    assert "You are blocked from making this change" in html
    assert "Repeated vandalism" in html
    assert "/user/blocked-editor/talk" in html


def test_protection_page_names_the_required_level(user):
    """Direct protection is explained with the level the caller does not meet."""
    editor = _editor()
    page = make_page(title="Protected Edit", author=user)
    protect_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        protection={"edit": "sysop"},
    )
    client = Client()
    client.force_login(editor)

    response = client.get("/edit/Protected_Edit")

    assert response.status_code == 403
    html = response.content.decode()
    assert "This page is protected" in html
    assert "administrator" in html


def test_cascading_protection_has_its_own_explanation(user):
    """Protection inherited through a transcluded template is not called direct."""
    editor = _editor()
    create_page(title="Cascade Leaf", namespace=10, main_content="Leaf", author=user)
    create_page(
        title="Cascade Middle",
        namespace=10,
        main_content="{{Cascade Leaf}}",
        author=user,
    )
    guard = create_page(
        title="Cascade Guard",
        main_content="{{Cascade Middle}}",
        author=user,
    ).value
    protect_page(
        page_id=guard.pk,
        author=user,
        base_revid=guard.current_revision_id,
        protection={"edit": "sysop"},
        cascade=True,
    )
    client = Client()
    client.force_login(editor)

    response = client.get("/edit/Template:Cascade_Leaf")

    assert response.status_code == 403
    html = response.content.decode()
    assert "protected through a template it uses" in html
    assert "administrator" in html


@pytest.mark.parametrize(
    "route",
    [
        "/edit/Restricted%20Action",
        "/move/Restricted%20Action",
        "/delete/Restricted%20Action",
        "/protect/Restricted%20Action",
    ],
)
def test_action_routes_render_the_shared_page(plain_user, user, route):
    """Edit, move, delete and protect all use the shared 403 template."""
    make_page(title="Restricted Action", author=user)
    client = Client()
    client.force_login(plain_user)

    response = client.get(route)

    assert response.status_code == 403
    html = response.content.decode()
    assert "You do not have permission to" in html
    assert "Restricted Action" in html


def test_create_and_upload_denials_are_friendly():
    """The create and upload entry points share the anonymous sign-in page."""
    for route in ("/new/", "/upload/"):
        response = Client().get(route)
        assert response.status_code == 403
        html = response.content.decode()
        assert "Sign in to continue" in html


def test_ip_block_uses_html_for_browsers_and_json_for_api(user):
    """The same blocked address is explained as a page in a browser and JSON in the API."""
    block_ip(blocked_by=user, ip="127.0.0.1", soft=True)

    browser = Client().post(
        "/edit/Blocked%20IP",
        {"main": "text", "base_revid": 0, "comment": ""},
        REMOTE_ADDR="127.0.0.1",
    )
    api = Client().post("/api/v1/pages/", {}, REMOTE_ADDR="127.0.0.1")

    assert browser.status_code == 403
    assert "Your network address is blocked" in browser.content.decode()
    assert api.status_code == 403
    assert api.json()["error"]["code"] == "ip_blocked"


def test_missing_action_target_renders_a_404_page_with_next_steps(user):
    """A missing move/delete target uses the shared 404 page, not a bare response."""
    client = Client()
    client.force_login(_editor("friendly-mover"))

    response = client.get("/move/Missing%20Page")

    assert response.status_code == 404
    html = response.content.decode()
    assert "This page does not exist" in html
    assert "/edit/Missing%20Page" in html
    assert "/search/?" in html
    assert "Missing Page" in html
