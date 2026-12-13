"""Block-parity behaviour: flags, talk page, hideuser, ids and hooks."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group

from apps.core.exceptions import PermissionDenied
from apps.core.hooks import register_hook, unregister_hook
from apps.core.namespaces import USER_TALK
from apps.core.permissions import can, can_view_hidden_block
from apps.core.services.pages import create_page
from apps.special.models import OperationLog
from apps.user.exceptions import BlockNotFound, InvalidBlock
from apps.user.models import Block
from apps.user.services.blocks import (
    block_user,
    unblock_block,
    unblock_user,
)
from common.hooks import HookVeto
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
User = get_user_model()


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_new_flags_have_parity_defaults(user):
    """Existing and new rows default to no email, no talk exception and no hide."""
    target = make_user(username="flag-target")
    block = Block.objects.create(target=target, blocked_by=user)

    assert block.noemail is True
    assert block.allow_usertalk is False
    assert block.hide_user is False


def test_noemail_gates_email_only(user):
    """Reads stay open and only email is blocked when noemail is set."""
    target = _member("autoconfirmed", "email-target")
    page = make_page(title="Email Page", author=user)

    block_user(target=target, blocked_by=user, noemail=True)

    assert can(target, "read", page) is True
    assert can(target, "send_email") is False
    assert can(target, "edit", page) is False


def test_noemail_false_allows_email_while_blocked(user):
    """A block with noemail=False leaves wiki-mediated email usable."""
    target = _member("autoconfirmed", "email-allowed")
    block_user(target=target, blocked_by=user, noemail=False)

    assert can(target, "send_email") is True
    # Other writes are still denied by the sitewide block.
    assert can(target, "edit") is False


def test_allow_usertalk_only_exempts_own_talk_page(user):
    """The exception covers the target's own User talk: page and nothing else."""
    target = _member("user", "talk-target")
    other = make_user(username="talk-other")
    talk = make_page(title="talk-target", namespace=USER_TALK, author=user)
    other_talk = make_page(title="talk-other", namespace=USER_TALK, author=user)
    article = make_page(title="Talk Target Article", author=user)

    block_user(target=target, blocked_by=user, allow_usertalk=True)

    assert can(target, "edit", talk) is True
    assert can(target, "edit", other_talk) is False
    assert can(target, "edit", article) is False
    assert can(target, "move", talk) is False
    assert can(target, "delete", talk) is False
    assert other.username == "talk-other"


def test_allow_usertalk_requires_the_flag(user):
    """Without allow_usertalk even the own talk page stays blocked."""
    target = _member("user", "talk-blocked")
    talk = make_page(title="talk-blocked", namespace=USER_TALK, author=user)
    block_user(target=target, blocked_by=user, allow_usertalk=False)

    assert can(target, "edit", talk) is False


def test_allow_usertalk_requires_every_active_block(user):
    """A stale permissive row cannot override a newer restrictive block."""
    from datetime import timedelta

    from django.utils import timezone

    target = _member("user", "talk-stale")
    talk = make_page(title="talk-stale", namespace=USER_TALK, author=user)
    now = timezone.now()
    Block.objects.create(
        target=target,
        blocked_by=user,
        allow_usertalk=True,
        start_at=now - timedelta(days=2),
    )
    Block.objects.create(
        target=target,
        blocked_by=user,
        allow_usertalk=False,
        start_at=now - timedelta(days=1),
    )

    assert can(target, "edit", talk) is False


def test_talk_page_parser_rejects_other_namespace_prefix(user):
    """A synthetic title whose parsed namespace is not USER_TALK is rejected."""
    target = _member("user", "talk-trick")
    block_user(target=target, blocked_by=user, allow_usertalk=True)

    assert (
        can(
            target,
            "edit",
            title="User:talk-trick",
            namespace=USER_TALK,
        )
        is False
    )
    # The canonical talk key still works.
    assert (
        can(
            target,
            "edit",
            title="talk-trick",
            namespace=USER_TALK,
        )
        is True
    )


def test_allow_usertalk_creation_path(user):
    """The blocked user may create the own talk page when the flag is set."""
    allowed = _member("user", "talk-creator")
    denied = _member("user", "talk-denied")
    block_user(target=allowed, blocked_by=user, allow_usertalk=True)
    block_user(target=denied, blocked_by=user, allow_usertalk=False)

    page = create_page(
        title="user_talk:talk-creator",
        namespace=USER_TALK,
        main_content="Hello",
        author=allowed,
    ).value
    assert page.namespace == USER_TALK

    with pytest.raises(PermissionDenied):
        create_page(
            title="User talk:talk-denied",
            namespace=USER_TALK,
            main_content="Hello",
            author=denied,
        )


def test_hide_user_requires_permission(user):
    """A sysop without user.hide_user cannot create a hidden block."""
    target = make_user(username="hidden-target")
    sysop = _member("sysop", "plain-sysop")

    with pytest.raises(InvalidBlock):
        block_user(target=target, blocked_by=sysop, hide_user=True)

    assert not Block.objects.filter(target=target).exists()


def test_hide_user_redacts_operation_log(user):
    """The operation log stores no username or target id for a hidden block."""
    target = make_user(username="secret-target")
    suppressor = _member("sysop", "suppressing-sysop")
    suppressor.groups.add(Group.objects.get(name="suppress"))

    block = block_user(target=target, blocked_by=suppressor, hide_user=True)

    row = OperationLog.objects.get(event="user.blocked", details__block_id=block.pk)
    assert row.target_title == "(hidden)"
    assert row.target_id is None
    assert row.details["hide_user"] is True
    assert "secret-target" not in str(row.details)


def test_can_view_hidden_block(user):
    """The target and hide-user holders see hidden targets; others do not."""
    target = make_user(username="visible-to-self")
    suppressor = _member("sysop", "hide-holder")
    suppressor.groups.add(Group.objects.get(name="suppress"))
    sysop = _member("sysop", "hide-outsider")
    block = block_user(target=target, blocked_by=suppressor, hide_user=True)

    assert can_view_hidden_block(target, block) is True
    assert can_view_hidden_block(suppressor, block) is True
    assert can_view_hidden_block(sysop, block) is False


def test_display_target_for_redacts_hidden_username(user):
    """The model helper is the single redaction entry point for read paths."""
    target = make_user(username="helper-secret")
    suppressor = _member("sysop", "helper-holder")
    suppressor.groups.add(Group.objects.get(name="suppress"))
    sysop = _member("sysop", "helper-outsider")
    block = block_user(target=target, blocked_by=suppressor, hide_user=True)

    assert block.display_target_for(suppressor) == "helper-secret"
    assert block.display_target_for(target) == "helper-secret"
    assert block.display_target_for(sysop) == "(hidden)"
    assert block.display_target_for(None) == "(hidden)"


def test_unblock_block_lifts_one_row_and_derived_autoblocks(user):
    """A block id lifts only that row and its derived autoblock."""
    target = make_user(username="one-of-two")
    target.last_used_ip = "203.0.113.77"
    target.save(update_fields=["last_used_ip"])

    source = block_user(target=target, blocked_by=user, autoblock=True)
    other = block_user(target=target, blocked_by=user)
    derived = Block.objects.get(autoblock_source=source)

    assert unblock_block(block_id=source.pk, unblocked_by=user) == 2

    source.refresh_from_db()
    derived.refresh_from_db()
    other.refresh_from_db()
    assert source.unblocked_at is not None
    assert derived.unblocked_at is not None
    assert other.unblocked_at is None


def test_unblock_block_validates_existence_and_state(user):
    """Missing ids are 404-ish block errors; inactive rows are rejected."""
    target = make_user(username="inactive-target")
    block = block_user(target=target, blocked_by=user)

    with pytest.raises(BlockNotFound):
        unblock_block(block_id=999999, unblocked_by=user)

    unblock_block(block_id=block.pk, unblocked_by=user)
    with pytest.raises(InvalidBlock):
        unblock_block(block_id=block.pk, unblocked_by=user)


def test_unblock_block_requires_permission(user):
    """A caller without user.unblock_user is refused."""
    target = make_user(username="guard-target")
    block = block_user(target=target, blocked_by=user)
    editor = _member("user", "guard-editor")

    with pytest.raises(PermissionDenied):
        unblock_block(block_id=block.pk, unblocked_by=editor)


def test_block_create_hook_can_veto(user):
    """A block.create listener can abort the write before any row exists."""
    target = make_user(username="veto-target")

    def veto(**_):
        """Refuse the block."""
        raise HookVeto("blocked by policy")

    register_hook("block.create", "test.block-veto", veto)
    try:
        with pytest.raises(InvalidBlock, match="blocked by policy"):
            block_user(target=target, blocked_by=user)
    finally:
        unregister_hook("block.create", "test.block-veto")

    assert not Block.objects.filter(target=target).exists()


def test_block_lift_hook_can_veto(user):
    """A block.lift listener leaves the active block untouched."""
    target = make_user(username="lift-veto-target")
    block = block_user(target=target, blocked_by=user)

    def veto(**_):
        """Refuse the lift."""
        raise HookVeto("leave it in place")

    register_hook("block.lift", "test.lift-veto", veto)
    try:
        with pytest.raises(InvalidBlock, match="leave it in place"):
            unblock_user(target=target, unblocked_by=user)
    finally:
        unregister_hook("block.lift", "test.lift-veto")

    block.refresh_from_db()
    assert block.unblocked_at is None
