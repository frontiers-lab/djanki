"""MediaWiki adapter partial-block surface tests (ADR 0035)."""

from __future__ import annotations

import pytest
from rest_framework.test import APIClient

from apps.user.models import Block, BlockRestriction
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _client(user) -> APIClient:
    """Return an authenticated API client."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def test_action_block_accepts_pipe_restrictions(user):
    """pagerestrictions, namespacerestrictions and actionrestrictions reach the row."""
    target = make_user(username="mw-partial-target")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "noemail": False,
            "actionrestrictions": "edit|move",
            "pagerestrictions": "MW Partial Page|MW Other Page",
            "namespacerestrictions": "0|1",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["block"]["restrictions"] == [
        {"kind": "action", "value": "edit"},
        {"kind": "action", "value": "move"},
        {"kind": "namespace", "value": "0"},
        {"kind": "namespace", "value": "1"},
        {"kind": "page", "value": "mw other page"},
        {"kind": "page", "value": "mw partial page"},
    ]
    block = Block.objects.get(target=target)
    assert {(row.kind, row.value) for row in block.restrictions.all()} == {
        ("action", "edit"),
        ("action", "move"),
        ("page", "mw partial page"),
        ("page", "mw other page"),
        ("namespace", "0"),
        ("namespace", "1"),
    }


def test_action_block_rejects_unknown_action_restriction(user):
    """Unknown action names produce a field-specific validation error."""
    target = make_user(username="mw-partial-bad-action")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "actionrestrictions": "edit|fly",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert response.data["error"]["djanki_code"] == "validation_error"
    assert "actionrestrictions" in response.data["error"]["details"]
    assert not Block.objects.filter(target=target).exists()


def test_action_block_rejects_unknown_namespace_restriction(user):
    """Namespaces are validated against the registry."""
    target = make_user(username="mw-partial-bad-namespace")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "namespacerestrictions": "999999",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "namespacerestrictions" in response.data["error"]["details"]
    assert not Block.objects.filter(target=target).exists()


def test_action_block_rejects_invalid_page_restriction(user):
    """Page titles are normalized at the adapter boundary."""
    target = make_user(username="mw-partial-bad-page")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "pagerestrictions": "#",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "pagerestrictions" in response.data["error"]["details"]


def test_action_block_rejects_hideuser_with_restrictions(user):
    """hideuser cannot be combined with partial restrictions."""
    target = make_user(username="mw-partial-hidden")
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": target.username,
            "hideuser": True,
            "actionrestrictions": "edit",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "hideuser" in response.data["error"]["details"]
    assert not Block.objects.filter(target=target).exists()


def test_action_block_restrictions_only_for_block(user):
    """Restriction parameters are rejected for unrelated actions."""
    response = _client(user).post(
        "/api.php",
        {
            "action": "unblock",
            "user": "203.0.113.92",
            "actionrestrictions": "edit",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "actionrestrictions" in response.data["error"]["details"]


def test_list_blocks_returns_grouped_restrictions(user):
    """list=blocks exposes page, namespace and action restriction arrays."""
    target = make_user(username="mw-partial-list")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[
            ("action", "edit"),
            ("page", "MW Listed Page"),
            ("namespace", "1"),
        ],
    )

    response = _client(user).get(
        "/api.php",
        {
            "action": "query",
            "list": "blocks",
            "bkusers": target.username,
            "format": "json",
        },
    )

    assert response.status_code == 200
    row = response.data["query"]["blocks"][0]
    assert row["restrictions"] == ["mw listed page"]
    assert row["pagerestrictions"] == ["mw listed page"]
    assert row["namespacerestrictions"] == [1]
    assert row["actionrestrictions"] == ["edit"]


def test_action_block_accepts_restrictions_for_ip_target(user):
    """Partial action restrictions are accepted for IP targets too."""
    response = _client(user).post(
        "/api.php",
        {
            "action": "block",
            "user": "203.0.113.93",
            "actionrestrictions": "edit",
            "format": "json",
        },
        format="json",
    )

    assert response.status_code == 200
    block = Block.objects.get(target_ip="203.0.113.93")
    assert BlockRestriction.objects.filter(block=block, kind="action", value="edit").exists()
