"""MediaWiki adapter parity tests for block flags, redaction and block ids."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.special.models import OperationLog
from apps.user.models import Block
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _client(user) -> APIClient:
    """Return an authenticated API client."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_action_block_accepts_parity_flags(user):
    """noemail, allowusertalk and hideuser map onto the block row."""
    target = make_user(username="mw-parity-target")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "reason": "mw parity",
            "noemail": False,
            "allowusertalk": True,
            "hideuser": True,
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["block"]["noemail"] is False
    assert response.data["block"]["allowusertalk"] is True
    assert response.data["block"]["hideuser"] is True
    block = Block.objects.get(target=target)
    assert block.noemail is False
    assert block.allow_usertalk is True
    assert block.hide_user is True


def test_action_block_defaults_to_no_email(user):
    """Omitting noemail keeps the historical no-email behaviour."""
    target = make_user(username="mw-default-email")
    response = _client(user).post(
        "/api.php",
        {"action": "block", "user": target.username, "format": "json"},
        format="json",
    )

    assert response.status_code == 200
    assert Block.objects.get(target=target).noemail is True


def test_action_block_hideuser_requires_right(user):
    """A sysop without user.hide_user gets a domain error, not a row."""
    target = make_user(username="mw-hide-target")
    sysop = _member("sysop", "mw-plain-sysop")

    response = _client(sysop).post(
        "/api.php",
        {"action": "block", "user": target.username, "hideuser": True, "format": "json"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert response.data["error"]["djanki_code"] == "invalid_block"
    assert not Block.objects.filter(target=target).exists()


def test_action_block_rejects_account_flags_for_ip(user):
    """hideuser and allowusertalk require a username target."""
    response = _client(user).post(
        "/api.php",
        {"action": "block", "user": "203.0.113.30", "hideuser": True, "format": "json"},
        format="json",
    )
    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert not Block.objects.filter(target_ip="203.0.113.30").exists()


def test_action_unblock_by_id(user):
    """action=unblock&id= lifts exactly one row."""
    target = make_user(username="mw-lift-target")
    first = block_user(target=target, blocked_by=user)
    second = block_user(target=target, blocked_by=user)

    response = _client(user).post(
        "/api.php",
        {"action": "unblock", "id": first.pk, "reason": "one", "format": "json"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["unblock"]["unblocked"] == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.unblocked_at is not None
    assert second.unblocked_at is None


def test_action_unblock_requires_id_or_user(user):
    """An unblock without a selector is a validation error."""
    response = _client(user).post(
        "/api.php",
        {"action": "unblock", "format": "json"},
        format="json",
    )
    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"


def test_list_blocks_redacts_hidden_targets(user):
    """The block listing hides a username from callers without user.hide_user."""
    target = make_user(username="mw-secret-target")
    block_user(target=target, blocked_by=user, hide_user=True)
    sysop = _member("sysop", "mw-block-viewer")

    response = _client(sysop).get(
        "/api.php",
        {"action": "query", "list": "blocks", "bkusers": target.username},
    )

    assert response.status_code == 200
    row = response.data["query"]["blocks"][0]
    assert row["user"] == "(hidden)"
    assert row["hideuser"] is True
    assert "mw-secret-target" not in str(row)


def test_logevents_redacts_hidden_block(user):
    """The log row written for a hidden block carries no username."""
    target = make_user(username="mw-log-secret")
    block_user(target=target, blocked_by=user, hide_user=True)
    sysop = _member("sysop", "mw-log-viewer")

    response = _client(sysop).get(
        "/api.php",
        {"action": "query", "list": "logevents", "letype": "block", "lelimit": "50"},
    )

    assert response.status_code == 200
    rows = response.data["query"]["logevents"]
    assert rows
    assert rows[0]["title"] == "(hidden)"
    assert "mw-log-secret" not in str(rows)
    assert OperationLog.objects.get(event="user.blocked").target_title == "(hidden)"
