"""Tests for account renaming (ADR 0042)."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from rest_framework.test import APIClient

from apps.core.exceptions import PermissionDenied
from apps.core.models import Revision
from apps.core.namespaces import USER, USER_TALK
from apps.core.selectors import get_active_binding
from apps.special.models import OperationLog
from apps.user.exceptions import InvalidUserRename
from apps.user.models import AuthEvent, Block, GroupGrant, WikiUser
from apps.user.services.rename import rename_user
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _target(username: str = "rename-target") -> WikiUser:
    """Create the account that will be renamed."""
    target = make_user(username=username)
    target.groups.add(Group.objects.get(name="user"))
    return target


def test_rename_updates_name_and_snapshots(user):
    """The account row and every display-name snapshot move to the new name."""
    target = _target()
    other = make_user(username="other-account")
    revision = Revision.objects.filter(author=target).first()
    if revision is None:
        page = make_page(title="Target page", author=target)
        assert page.current_revision_id is not None
        revision = Revision.objects.get(pk=page.current_revision_id)
    comment = revision.comment

    Block.objects.create(
        target=other,
        blocked_by=target,
        blocked_by_name=target.username,
        reason="example",
    )
    target_block = Block.objects.create(
        target=target,
        blocked_by=user,
        blocked_by_name=user.username,
        reason="targeted",
    )
    GroupGrant.objects.create(
        user=other,
        group=Group.objects.get(name="bot"),
        granted_by=target,
        granted_by_name=target.username,
    )
    OperationLog.objects.create(
        event="user.rights_changed",
        target_type="user",
        target_id=other.pk,
        target_title=other.username,
        actor=target,
        actor_name=target.username,
    )
    AuthEvent.objects.create(
        event="auth.login",
        user=target,
        username=target.username,
        identifier_hash="hash",
    )

    result = rename_user(
        user=target,
        new_username="renamed-target",
        performer=user,
        reason="requested",
        move_pages=False,
    )

    assert result.old_username == "rename-target"
    assert result.new_username == "renamed-target"
    target.refresh_from_db()
    assert target.username == "renamed-target"
    assert target.pk == result.user.pk

    revision.refresh_from_db()
    assert revision.author_name == "renamed-target"
    assert revision.comment == comment

    block = Block.objects.get(target=other)
    assert block.blocked_by_name == "renamed-target"
    assert block.blocked_by_id == target.pk
    target_block.refresh_from_db()
    assert target_block.target_id == target.pk
    assert target_block.display_target == "renamed-target"

    grant = GroupGrant.objects.get(user=other)
    assert grant.granted_by_name == "renamed-target"

    log = OperationLog.objects.get(event="user.rights_changed")
    assert log.actor_name == "renamed-target"

    event = OperationLog.objects.get(event="user.renamed")
    assert event.target_title == "renamed-target"
    assert event.details == {
        "old_username": "rename-target",
        "new_username": "renamed-target",
        "moved_pages": [],
        "skipped_pages": [],
    }

    auth_event = AuthEvent.objects.get(user=target)
    assert auth_event.username == "renamed-target"


def test_rename_updates_user_targeted_log_titles(user):
    """User-targeted operation rows show the new name; the FK target is unchanged."""
    target = _target()
    OperationLog.objects.create(
        event="user.blocked",
        target_type="user",
        target_id=target.pk,
        target_title=target.username,
        actor=user,
        actor_name=user.username,
    )

    rename_user(user=target, new_username="new-target", performer=user, move_pages=False)

    log = OperationLog.objects.get(event="user.blocked")
    assert log.target_title == "new-target"
    assert log.target_id == target.pk


def test_rename_requires_permission(plain_user):
    """A caller without ``user.change_user_rights`` cannot rename."""
    target = _target()

    with pytest.raises(PermissionDenied):
        rename_user(user=target, new_username="new-name", performer=plain_user)

    target.refresh_from_db()
    assert target.username == "rename-target"


def test_rename_rejects_duplicate_invalid_and_same_names(user):
    """Taken, empty, over-long and unchanged names all raise a domain error."""
    target = _target()
    make_user(username="taken-name")

    for new_name in ("taken-name", "TAKEN-NAME", "", "x" * 151, target.username):
        with pytest.raises(InvalidUserRename):
            rename_user(user=target, new_username=new_name, performer=user, move_pages=False)

    target.refresh_from_db()
    assert target.username == "rename-target"


def test_rename_moves_user_and_talk_pages(user):
    """Existing User: and User talk: pages move to the new username."""
    target = _target()
    user_page = make_page(title=f"User:{target.username}", namespace=USER, author=user)
    talk_page = make_page(title=f"User talk:{target.username}", namespace=USER_TALK, author=user)

    result = rename_user(
        user=target,
        new_username="page-owner",
        performer=user,
        reason="rename",
        move_pages=True,
    )

    assert result.moved_pages == ["User:rename-target", "User talk:rename-target"]
    assert result.skipped_pages == []

    for page, namespace in ((user_page, USER), (talk_page, USER_TALK)):
        page.refresh_from_db()
        assert page.primary_title == "page-owner"
        new_binding = get_active_binding(namespace, "page-owner")
        assert new_binding is not None
        assert new_binding.page_id == page.pk
        old_binding = get_active_binding(namespace, "rename-target")
        assert old_binding is None or old_binding.page_id != page.pk


def test_rename_skips_missing_pages(user):
    """A missing user page is skipped and does not abort the rename."""
    target = _target()

    result = rename_user(
        user=target,
        new_username="without-pages",
        performer=user,
        move_pages=True,
    )

    assert result.moved_pages == []
    assert result.skipped_pages == []
    target.refresh_from_db()
    assert target.username == "without-pages"


def test_rename_skips_one_missing_page(user):
    """Only the page that exists is moved; the other namespace is ignored."""
    target = _target()
    talk_page = make_page(title=f"User talk:{target.username}", namespace=USER_TALK, author=user)

    result = rename_user(
        user=target,
        new_username="talk-owner",
        performer=user,
        move_pages=True,
    )

    assert result.moved_pages == ["User talk:rename-target"]
    assert result.skipped_pages == []
    talk_page.refresh_from_db()
    assert talk_page.primary_title == "talk-owner"


def test_api_rename_parity(user, plain_user):
    """REST renames through the same service and returns the move summary."""
    make_page(title=f"User:{plain_user.username}", namespace=USER, author=user)
    client = APIClient()
    client.force_authenticate(user=user)

    response = client.post(
        f"/api/v1/users/{plain_user.pk}/rename",
        {"username": "api-renamed", "reason": "api request", "move_pages": True},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["old_username"] == plain_user.username
    assert response.data["new_username"] == "api-renamed"
    assert response.data["moved_pages"] == [f"User:{plain_user.username}"]
    plain_user.refresh_from_db()
    assert plain_user.username == "api-renamed"
    assert OperationLog.objects.filter(event="user.renamed").exists()


def test_api_rename_permission_and_duplicate_errors(user, plain_user):
    """REST returns the shared 403 and 400 error envelopes."""
    make_user(username="api-taken")
    unprivileged = APIClient()
    unprivileged.force_authenticate(user=plain_user)

    denied = unprivileged.post(
        f"/api/v1/users/{user.pk}/rename",
        {"username": "should-not-happen"},
        format="json",
    )
    assert denied.status_code == 403
    assert denied.data["error"]["code"] == "permission_denied"

    privileged = APIClient()
    privileged.force_authenticate(user=user)
    duplicate = privileged.post(
        f"/api/v1/users/{plain_user.pk}/rename",
        {"username": "api-taken"},
        format="json",
    )
    assert duplicate.status_code == 400
    assert duplicate.data["error"]["code"] == "invalid_user_rename"


def test_web_rename_form(user):
    """The special page loads an account and renames it after a POST."""
    target = _target()
    client = Client()
    client.force_login(user)

    loaded = client.get(f"/special/rename-user/?user={target.username}")
    assert loaded.status_code == 200
    assert target.username.encode() in loaded.content

    saved = client.post(
        "/special/rename-user/",
        {
            "user": target.username,
            "new_username": "web-renamed",
            "reason": "web request",
            "move_pages": "on",
        },
    )
    assert saved.status_code == 200
    assert b"web-renamed" in saved.content
    target.refresh_from_db()
    assert target.username == "web-renamed"


def test_web_rename_requires_permission(plain_user):
    """The browser page is gated by ``user.change_user_rights``."""
    client = Client()
    client.force_login(plain_user)

    assert client.get("/special/rename-user/").status_code == 403
