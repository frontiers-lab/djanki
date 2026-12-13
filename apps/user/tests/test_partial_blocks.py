"""Partial-block services and permission evaluation (ADR 0035)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.core.exceptions import PermissionDenied
from apps.core.namespaces import PROJECT, USER_TALK
from apps.core.permissions import can
from apps.core.services.pages import create_page
from apps.special.models import OperationLog
from apps.user.exceptions import InvalidBlock
from apps.user.models import Block, BlockRestriction
from apps.user.services.blocks import block_ip, block_user, unblock_block
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
User = get_user_model()


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_no_restrictions_stays_sitewide(user):
    """A block without restriction rows keeps the pre-0035 sitewide behaviour."""
    target = _member("user", "partial-sitewide")
    page = make_page(title="Partial Sitewide Page", author=user)

    block = block_user(target=target, blocked_by=user)

    assert block.is_partial is False
    assert block.restriction_summary == []
    assert can(target, "read", page) is True
    assert can(target, "edit", page) is False
    assert can(target, "move", page) is False


def test_restrictions_create_partial_block(user):
    """Restriction mappings and pairs are normalized into rows."""
    target = _member("user", "partial-rows")

    block = block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[
            {"kind": "action", "value": "move"},
            ("page", "Partial Target"),
            {"kind": "namespace", "value": "Talk"},
        ],
    )

    rows = list(BlockRestriction.objects.filter(block=block).order_by("kind", "value"))
    assert [(row.kind, row.value) for row in rows] == [
        ("action", "move"),
        ("namespace", "1"),
        ("page", "partial target"),
    ]
    assert block.is_partial is True
    assert block.restriction_summary == [
        {"kind": "action", "value": "move"},
        {"kind": "namespace", "value": "1"},
        {"kind": "page", "value": "partial target"},
    ]


def test_partial_action_restriction_allows_other_actions(user):
    """Only the named action is denied; unrelated actions stay available."""
    target = _member("user", "partial-action")
    page = make_page(title="Partial Action Page", author=user)

    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[{"kind": "action", "value": "move"}],
    )

    assert can(target, "edit", page) is True
    assert can(target, "move", page) is False


def test_partial_edit_restriction_denies_editing(user):
    """An ``edit`` action restriction denies the edit permission."""
    target = _member("user", "partial-edit")
    page = make_page(title="Partial Edit Page", author=user)

    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )

    assert can(target, "edit", page) is False
    assert can(target, "move", page) is True


def test_partial_page_and_namespace_restrictions(user):
    """Page and namespace restrictions match the target page, not globally."""
    target = _member("user", "partial-scope")
    restricted = make_page(title="Partial Scoped Page", author=user)
    other = make_page(title="Partial Other Page", author=user)
    project = make_page(title="Partial Project Page", namespace=PROJECT, author=user)

    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("page", restricted.canonical_title_key)],
    )
    assert can(target, "edit", restricted) is False
    assert can(target, "edit", other) is True

    Block.objects.filter(target=target).update(unblocked_at=timezone.now())
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("namespace", str(PROJECT))],
    )
    assert can(target, "edit", project) is False
    assert can(target, "edit", other) is True


def test_partial_creation_path_honours_action_page_and_namespace(user):
    """A page-less edit check with title context is treated as creation."""
    target = _member("user", "partial-creator")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "create")],
    )
    with pytest.raises(PermissionDenied):
        create_page(title="Partial New Page", main_content="body", author=target)

    Block.objects.filter(target=target).update(unblocked_at=timezone.now())
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("page", "partial reserved")],
    )
    with pytest.raises(PermissionDenied):
        create_page(title="Partial Reserved", main_content="body", author=target)
    created = create_page(title="Partial Allowed", main_content="body", author=target).value
    assert created.canonical_title_key == "partial allowed"

    Block.objects.filter(target=target).update(unblocked_at=timezone.now())
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("namespace", str(PROJECT))],
    )
    with pytest.raises(PermissionDenied):
        create_page(
            title="Partial Project Created",
            namespace=PROJECT,
            main_content="body",
            author=target,
        )


def test_partial_edit_restriction_also_denies_creation(user):
    """``edit`` covers creation because both use the edit permission."""
    target = _member("user", "partial-edit-create")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )
    with pytest.raises(PermissionDenied):
        create_page(title="Partial Edit New", main_content="body", author=target)


def test_multiple_partial_blocks_union_restrictions(user):
    """Every active partial block contributes its restrictions."""
    target = _member("user", "partial-union")
    page = make_page(title="Partial Union Page", author=user)
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "move")],
    )

    assert can(target, "edit", page) is False
    assert can(target, "move", page) is False


def test_sitewide_block_overrides_partial_restrictions(user):
    """A sitewide row denies actions a partial row would have allowed."""
    target = _member("user", "partial-override")
    page = make_page(title="Partial Override Page", author=user)
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )
    block_user(target=target, blocked_by=user)

    assert can(target, "edit", page) is False
    assert can(target, "move", page) is False


def test_partial_talk_page_exception_requires_every_block(user):
    """allow_usertalk still exempts only the own talk page, with unanimity."""
    target = _member("user", "partial-talk")
    talk = make_page(title="partial-talk", namespace=USER_TALK, author=user)
    article = make_page(title="Partial Talk Article", author=user)
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        allow_usertalk=True,
        restrictions=[("action", "edit"), ("action", "move")],
    )
    assert can(target, "edit", talk) is True
    assert can(target, "edit", article) is False
    assert can(target, "move", talk) is False

    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        allow_usertalk=False,
        restrictions=[("action", "edit"), ("action", "move")],
    )
    assert can(target, "edit", talk) is False


def test_email_is_governed_by_noemail_and_action_restriction(user):
    """Either the noemail flag or an ``email`` action restriction denies email."""
    target = _member("autoconfirmed", "partial-email")
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "move")],
    )
    assert can(target, "send_email") is True

    Block.objects.filter(target=target).update(unblocked_at=timezone.now())
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "email")],
    )
    assert can(target, "send_email") is False

    Block.objects.filter(target=target).update(unblocked_at=timezone.now())
    block_user(
        target=target,
        blocked_by=user,
        noemail=True,
        restrictions=[("action", "move")],
    )
    assert can(target, "send_email") is False


def test_partial_block_validation(user):
    """Invalid, empty and duplicated restrictions are rejected."""
    target = make_user(username="partial-invalid")

    with pytest.raises(InvalidBlock):
        block_user(target=target, blocked_by=user, restrictions=[])
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[("action", "fly")],
        )
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[("namespace", "Nowhere")],
        )
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[("page", "bad|title")],
        )
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[("action", "edit"), ("action", "edit")],
        )
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[{"kind": "action"}],
        )
    assert not Block.objects.filter(target=target).exists()


def test_hide_user_rejects_partial_restrictions(user):
    """hide_user is a sitewide privacy action and cannot be partial."""
    target = make_user(username="partial-hidden")

    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            hide_user=True,
            restrictions=[("action", "edit")],
        )
    assert not Block.objects.filter(target=target).exists()


def test_partial_block_is_audited_with_restrictions(user):
    """The operation-log details list the restrictions for review."""
    target = make_user(username="partial-audit")
    block = block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit"), ("page", "Audit Page")],
    )

    row = OperationLog.objects.get(event="user.blocked", details__block_id=block.pk)
    assert row.details["restrictions"] == [
        {"kind": "action", "value": "edit"},
        {"kind": "page", "value": "audit page"},
    ]


def test_partial_ip_block_records_restrictions(user):
    """IP and range blocks accept restrictions and expose them."""
    block = block_ip(
        blocked_by=user,
        ip="203.0.113.90",
        restrictions=[("action", "edit"), ("namespace", "0")],
    )

    assert block.is_partial is True
    assert block.restriction_values("action") == ["edit"]
    assert block.restriction_values("namespace") == ["0"]


def test_invalid_page_title_raises_invalid_block(user):
    """Title normalization failures surface as block errors."""
    target = make_user(username="partial-bad-title")
    with pytest.raises(InvalidBlock):
        block_user(
            target=target,
            blocked_by=user,
            restrictions=[("page", "#")],
        )


def test_unblock_block_lifts_a_partial_row(user):
    """Block-id lift works unchanged and keeps restriction history rows."""
    target = make_user(username="partial-lift")
    block = block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "move")],
    )

    assert unblock_block(block_id=block.pk, unblocked_by=user) == 1

    block.refresh_from_db()
    assert block.is_active is False
    assert BlockRestriction.objects.filter(block=block).count() == 1


def test_partial_ip_block_allows_reads_but_denies_write_action(user):
    """A partial IP block no longer behaves as a sitewide hard block for reads."""
    block_ip(
        blocked_by=user,
        ip="203.0.113.99",
        restrictions=[("action", "edit")],
    )
    client = Client()

    assert client.get("/api/v1/pages/", REMOTE_ADDR="203.0.113.99").status_code == 200
    response = client.post("/api/v1/pages/", {}, REMOTE_ADDR="203.0.113.99")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ip_blocked"


def test_sitewide_ip_block_still_denies_reads(user):
    """A restriction-free IP block keeps the hard-block read denial."""
    block_ip(blocked_by=user, ip="203.0.113.98")
    response = Client().get("/api/v1/pages/", REMOTE_ADDR="203.0.113.98")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "ip_blocked"


def test_partial_block_check_query_budget(user, django_assert_num_queries):
    """A blocked-user permission check does not scale with restrictions or rows."""
    target = _member("user", "partial-perf")
    page = make_page(title="Partial Perf Page", author=user)
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )
    # Warm the permission and group caches for the target user.
    assert can(target, "edit", page) is False
    with django_assert_num_queries(2):
        assert can(target, "edit", page) is False

    active_block = Block.active_for(target).first()
    assert active_block is not None
    for value in ("move", "delete", "upload", "email", "create"):
        BlockRestriction.objects.create(
            block=active_block,
            kind="action",
            value=value,
        )
    block_user(
        target=target,
        blocked_by=user,
        noemail=False,
        restrictions=[("action", "edit")],
    )
    with django_assert_num_queries(2):
        assert can(target, "edit", page) is False
