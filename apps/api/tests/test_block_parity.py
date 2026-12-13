"""REST parity tests for the block flags, redaction and block-id lift."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.user.models import Block
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db
User = get_user_model()


def _client(user) -> APIClient:
    """Return an authenticated DRF client."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_block_accepts_parity_flags(api_client):
    """Block creation accepts and returns noemail, allow_usertalk and hide_user."""
    target = make_user(username="api-parity-target")

    response = api_client.post(
        f"/api/v1/users/{target.pk}/block",
        {
            "reason": "parity",
            "noemail": False,
            "allow_usertalk": True,
            "hide_user": True,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.data["noemail"] is False
    assert response.data["allow_usertalk"] is True
    assert response.data["hide_user"] is True
    block = Block.objects.get(pk=response.data["id"])
    assert block.noemail is False
    assert block.allow_usertalk is True
    assert block.hide_user is True


def test_hide_user_requires_permission():
    """A sysop without user.hide_user receives invalid_block."""
    target = make_user(username="api-hide-target")
    sysop = _member("sysop", "api-plain-sysop")

    response = _client(sysop).post(
        f"/api/v1/users/{target.pk}/block",
        {"hide_user": True},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error"]["code"] == "invalid_block"
    assert not Block.objects.filter(target=target).exists()


def test_block_lists_redact_hidden_targets(user):
    """Callers without user.hide_user see a placeholder username."""
    target = make_user(username="api-secret-target")
    block = block_user(target=target, blocked_by=user, hide_user=True)
    sysop = _member("sysop", "api-block-viewer")
    response = _client(sysop).get(f"/api/v1/users/{target.pk}/blocks/")

    assert response.status_code == 200
    row = response.data["results"][0]
    assert row["id"] == block.pk
    assert row["target_username"] is None
    assert row["target"] is None
    assert row["target_label"] == "(hidden)"
    assert "api-secret-target" not in str(row)


def test_block_list_shows_hidden_target_to_self(user):
    """The blocked user always sees the own block."""
    target = make_user(username="api-self-target")
    target.groups.add(Group.objects.get(name="user"))
    block_user(target=target, blocked_by=user, hide_user=True)

    response = _client(target).get(f"/api/v1/users/{target.pk}/blocks/")

    assert response.status_code == 200
    assert response.data["results"][0]["target_username"] == "api-self-target"


def test_anonymous_block_list_redacts_hidden_target(user):
    """Anonymous readers never see the hidden username in block history."""
    target = make_user(username="api-anon-secret")
    block_user(target=target, blocked_by=user, hide_user=True)

    response = APIClient().get(f"/api/v1/users/{target.pk}/blocks/")
    body = response.content.decode()

    assert response.status_code == 200
    assert "(hidden)" in body
    assert "api-anon-secret" not in body


def test_operation_history_redacts_hidden_block(user):
    """The unified operation feed contains no hidden username."""
    target = make_user(username="api-log-secret")
    block_user(target=target, blocked_by=user, hide_user=True)
    sysop = _member("sysop", "api-log-viewer")

    response = _client(sysop).get(
        "/api/v1/operations/", {"event": "user.blocked"}
    )
    body = response.content.decode()

    assert response.status_code == 200
    assert "(hidden)" in body
    assert "api-log-secret" not in body


def test_lift_block_by_id(user):
    """POST /blocks/{id}/lift lifts exactly one block."""
    target = make_user(username="api-lift-target")
    block = block_user(target=target, blocked_by=user)
    other = block_user(target=target, blocked_by=user)

    response = _client(user).post(
        f"/api/v1/blocks/{block.pk}/lift/",
        {"reason": "one row"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["unblocked"] == 1
    assert response.data["block_id"] == block.pk
    block.refresh_from_db()
    other.refresh_from_db()
    assert block.unblocked_at is not None
    assert other.unblocked_at is None


def test_lift_block_by_id_validates_missing_and_inactive(user):
    """Missing ids are 404; already-lifted rows are 400."""
    client = _client(user)
    missing = client.post("/api/v1/blocks/999999/lift/", {}, format="json")
    assert missing.status_code == 404
    assert missing.data["error"]["code"] == "block_not_found"

    target = make_user(username="api-inactive-target")
    block = block_user(target=target, blocked_by=user)
    assert client.post(f"/api/v1/blocks/{block.pk}/lift/", {}, format="json").status_code == 200
    repeated = client.post(f"/api/v1/blocks/{block.pk}/lift/", {}, format="json")
    assert repeated.status_code == 400
    assert repeated.data["error"]["code"] == "invalid_block"


def test_lift_block_by_id_requires_unblock_permission(user):
    """A caller without user.unblock_user receives 403."""
    target = make_user(username="api-guard-target")
    block = block_user(target=target, blocked_by=user)
    editor = _member("user", "api-guard-editor")

    response = _client(editor).post(f"/api/v1/blocks/{block.pk}/lift/", {}, format="json")

    assert response.status_code == 403
    assert response.data["error"]["code"] == "permission_denied"


def test_place_block_rejects_account_only_flags_for_ip(api_client):
    """hide_user and allow_usertalk are rejected for IP targets."""
    hidden = api_client.post(
        "/api/v1/blocks/",
        {"target_ip": "203.0.113.20", "hide_user": True},
        format="json",
    )
    talk = api_client.post(
        "/api/v1/blocks/",
        {"target_ip": "203.0.113.21", "allow_usertalk": True},
        format="json",
    )

    assert hidden.status_code == 400
    assert talk.status_code == 400
