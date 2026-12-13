"""REST partial-block surface tests (ADR 0035)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.user.models import Block, BlockRestriction
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _client(user) -> APIClient:
    """Return an authenticated DRF client."""
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def test_block_user_accepts_and_returns_restrictions(api_client):
    """A user block accepts restriction mappings and echoes the rows."""
    target = make_user(username="api-partial-target")

    response = api_client.post(
        f"/api/v1/users/{target.pk}/block",
        {
            "reason": "partial",
            "noemail": False,
            "restrictions": [
                {"kind": "action", "value": "edit"},
                {"kind": "page", "value": "API Partial Page"},
                {"kind": "namespace", "value": "0"},
            ],
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.data["restrictions"] == [
        {"kind": "action", "value": "edit"},
        {"kind": "namespace", "value": "0"},
        {"kind": "page", "value": "api partial page"},
    ]
    block = Block.objects.get(pk=response.data["id"])
    assert {(row.kind, row.value) for row in block.restrictions.all()} == {
        ("action", "edit"),
        ("page", "api partial page"),
        ("namespace", "0"),
    }


def test_block_user_rejects_invalid_restrictions(api_client):
    """Domain validation failures use the error envelope."""
    target = make_user(username="api-partial-invalid")

    response = api_client.post(
        f"/api/v1/users/{target.pk}/block",
        {"restrictions": [{"kind": "action", "value": "fly"}]},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error"]["code"] == "invalid_block"
    assert not Block.objects.filter(target=target).exists()


def test_block_user_rejects_empty_restrictions(api_client):
    """An explicit empty list is a partial block request without a restriction."""
    target = make_user(username="api-partial-empty")

    response = api_client.post(
        f"/api/v1/users/{target.pk}/block",
        {"restrictions": []},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error"]["code"] == "validation_error"
    assert not Block.objects.filter(target=target).exists()


def test_block_user_rejects_hide_user_with_restrictions(api_client):
    """hide_user and partial restrictions cannot be combined."""
    target = make_user(username="api-partial-hidden")

    response = api_client.post(
        f"/api/v1/users/{target.pk}/block",
        {
            "hide_user": True,
            "restrictions": [{"kind": "action", "value": "edit"}],
        },
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error"]["code"] == "validation_error"
    assert not Block.objects.filter(target=target).exists()


def test_place_block_accepts_restrictions_for_ip(api_client):
    """The polymorphic block endpoint forwards restrictions for IP targets."""
    response = api_client.post(
        "/api/v1/blocks/",
        {
            "target_ip": "203.0.113.91",
            "restrictions": [
                {"kind": "action", "value": "edit"},
                {"kind": "namespace", "value": "1"},
            ],
        },
        format="json",
    )

    assert response.status_code == 201
    block = Block.objects.get(pk=response.data["id"])
    assert block.target_ip == "203.0.113.91"
    assert {(row.kind, row.value) for row in block.restrictions.all()} == {
        ("action", "edit"),
        ("namespace", "1"),
    }


def test_block_history_exposes_restrictions(user):
    """GET user blocks returns the restriction rows per block."""
    target = make_user(username="api-partial-history")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "move")],
    )

    response = _client(user).get(f"/api/v1/users/{target.pk}/blocks/")

    assert response.status_code == 200
    assert response.data["results"][0]["restrictions"] == [{"kind": "action", "value": "move"}]


def test_hidden_block_redacts_restrictions(user):
    """Hidden targets do not leak their restriction pages through the listing."""
    target = make_user(username="api-partial-secret")
    block_user(
        target=target,
        blocked_by=user,
        hide_user=True,
    )
    # Restrictions cannot be combined with hide_user at the service, so create a
    # row manually to prove the serializer still redacts it.
    BlockRestriction.objects.create(
        block=Block.objects.get(target=target),
        kind="page",
        value="secret page",
    )
    outsider = make_user(username="api-partial-outsider")
    outsider.groups.add(Group.objects.get(name="sysop"))

    response = _client(outsider).get(f"/api/v1/users/{target.pk}/blocks/")

    assert response.status_code == 200
    row = response.data["results"][0]
    assert row["target_label"] == "(hidden)"
    assert row["restrictions"] == []
    assert "secret page" not in str(row)
