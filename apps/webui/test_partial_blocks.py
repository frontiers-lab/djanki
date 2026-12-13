"""Browser partial-block form and listing tests (ADR 0035)."""

from __future__ import annotations

import pytest
from django.test import Client

from apps.user.models import Block, BlockRestriction
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_block_form_places_partial_block(user, plain_user):
    """The browser form turns action, page and namespace inputs into restrictions."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/special/block/",
        {
            "target": plain_user.username,
            "reason": "partial",
            "action_restrictions": ["edit", "move"],
            "page_restrictions": "Browser Partial Page\nBrowser Other Page",
            "namespace_restrictions": ["0", "1"],
        },
    )

    assert response.status_code == 302
    block = Block.objects.get(target=plain_user)
    assert {(row.kind, row.value) for row in block.restrictions.all()} == {
        ("action", "edit"),
        ("action", "move"),
        ("page", "browser partial page"),
        ("page", "browser other page"),
        ("namespace", "0"),
        ("namespace", "1"),
    }


def test_block_form_rejects_hide_user_with_restrictions(user, plain_user):
    """hide_user and partial restrictions cannot be combined in the form."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/special/block/",
        {
            "target": plain_user.username,
            "hide_user": "on",
            "action_restrictions": ["edit"],
        },
    )

    assert response.status_code == 200
    assert not Block.objects.filter(target=plain_user).exists()
    assert b"partial restrictions" in response.content


def test_block_form_reports_invalid_page(user, plain_user):
    """An invalid page title is reported without creating a block."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/special/block/",
        {"target": plain_user.username, "page_restrictions": "#"},
    )

    assert response.status_code == 200
    assert not Block.objects.filter(target=plain_user).exists()


def test_block_listing_shows_restriction_badges(user):
    """The active-block listing renders page and action restriction badges."""
    target = make_user(username="browser-partial-target")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit"), ("page", "Browser Listed Page")],
    )

    client = Client()
    client.force_login(user)
    response = client.get("/special/blocks/")

    assert response.status_code == 200
    assert b"action: edit" in response.content
    assert b"page: browser listed page" in response.content


def test_unblock_page_shows_restriction_badges(user, plain_user):
    """The unblock preview renders the same restriction summary."""
    block = block_user(
        target=plain_user,
        blocked_by=user,
        noemail=False,
        restrictions=[("namespace", "1")],
    )

    client = Client()
    client.force_login(user)
    response = client.get("/special/unblock/", {"id": block.pk})

    assert response.status_code == 200
    assert b"namespace: 1" in response.content
    assert BlockRestriction.objects.filter(block=block).exists()
