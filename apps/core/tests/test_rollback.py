"""Service-level rollback tests (ADR 0031)."""

import pytest
from django.contrib.auth.models import Group, Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.core.constants import SlotRole
from apps.core.exceptions import (
    EditConflict,
    PageNotFound,
    PermissionDenied,
    RollbackError,
)
from apps.core.hooks import register_hook, unregister_hook
from apps.core.models.revision import Revision
from apps.core.models.tag import RevisionTag
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.core.services.protection import protect_page
from apps.core.services.revisions import get_revision_state
from apps.core.services.rollback import rollback_page
from apps.core.services.tags import revision_tag_names
from apps.special.models import OperationLog
from apps.user.models import Block
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _grant_group(user, name: str = "user"):
    """Add ``user`` to a seeded group so ordinary edits are permitted."""
    user.groups.add(Group.objects.get(name=name))
    return user


def _target_edits(page, target, contents):
    """Create consecutive revisions by ``target`` and return the newest revision."""
    revision = None
    for content in contents:
        page.refresh_from_db(fields=["current_revision", "revision_count"])
        current_revid = page.current_revision_id
        assert current_revid is not None
        revision = edit_page(
            page_id=page.pk,
            author=target,
            base_revid=current_revid,
            main=content,
        ).value
    assert revision is not None
    return revision


def test_rollback_reverts_one_edit_to_the_previous_state(user):
    """A single target edit is replaced by a revision reusing the earlier content."""
    target = _grant_group(make_user(username="vandal"))
    page = make_page(title="Rollback Single", main="Base text", author=user)
    base_revision = page.current_revision
    assert base_revision is not None
    top = _target_edits(page, target, ["Vandal text"])

    result = rollback_page(
        page_id=page.pk,
        actor=user,
        target_user=target,
        base_revid=top.pk,
    ).value

    page.refresh_from_db()
    assert page.current_revision_id == result.pk
    assert result.parent_revision_id == top.pk
    assert result.author_id == user.pk
    assert get_revision_state(result)[SlotRole.MAIN].text == "Base text"
    assert revision_tag_names(result) == ["rollback"]
    assert result.comment == (
        f"Reverted edits by vandal to last revision by {base_revision.author_name}"
    )
    # Immutable content rows are reused, not duplicated.
    assert (
        get_revision_state(result)[SlotRole.MAIN].pk
        == get_revision_state(base_revision)[SlotRole.MAIN].pk
    )
    assert (
        get_revision_state(result)[SlotRole.PROPERTIES].pk
        == get_revision_state(base_revision)[SlotRole.PROPERTIES].pk
    )


def test_rollback_reverts_a_contiguous_run_and_reports_every_revision(user):
    """Every consecutive target revision is reverted, newest first."""
    target = _grant_group(make_user(username="serial-vandal"))
    page = make_page(title="Rollback Run", main="Origin", author=user)
    base_revision = page.current_revision
    assert base_revision is not None
    top = _target_edits(page, target, ["One", "Two", "Three"])
    reverted_ids = list(
        page.revisions.order_by("-page_rev_number").values_list("pk", flat=True)[:3]
    )

    captured: dict = {}
    register_hook("rollback.perform", "test.rollback", lambda **context: captured.update(context))
    try:
        result = rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=top.pk,
        ).value
    finally:
        unregister_hook("rollback.perform", "test.rollback")

    assert get_revision_state(result)[SlotRole.MAIN].text == "Origin"
    assert (
        get_revision_state(result)[SlotRole.PROPERTIES].pk
        == get_revision_state(base_revision)[SlotRole.PROPERTIES].pk
    )
    assert captured["target_user"] == target
    assert captured["revision_id"] == result.pk
    assert list(captured["reverted_revision_ids"]) == reverted_ids

    log = OperationLog.objects.get(event="page.rolled_back")
    assert log.target_id == page.pk
    assert log.details["target_user_id"] == target.pk
    assert log.details["target_user_name"] == "serial-vandal"
    assert log.details["reverted_revision_ids"] == reverted_ids
    assert log.details["tags"] == ["rollback"]
    assert RevisionTag.objects.filter(revision=result, tag__name="rollback").exists()


def test_rollback_uses_an_explicit_summary(user):
    """A caller-supplied summary replaces the generated one."""
    target = _grant_group(make_user(username="summary-vandal"))
    page = make_page(title="Rollback Summary", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])

    result = rollback_page(
        page_id=page.pk,
        actor=user,
        target_user=target,
        base_revid=top.pk,
        summary="Undo test edits",
    ).value

    assert result.comment == "Undo test edits"


def test_rollback_rejects_a_top_revision_by_someone_else(user):
    """The newest revision must belong to the target; interleaving is not guessed at."""
    target = _grant_group(make_user(username="stale-vandal"))
    page = make_page(title="Rollback Stale", main="Base", author=target)
    target_revision = _target_edits(page, target, ["Target edit"])
    top = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=target_revision.pk,
        main="Another editor",
    ).value

    with pytest.raises(RollbackError):
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=top.pk,
        )
    assert Revision.objects.filter(page=page).count() == 3


def test_rollback_refuses_to_pass_the_first_revision(user):
    """A user's run that reaches the first revision cannot be rolled back."""
    target = _grant_group(make_user(username="first-vandal"))
    page = make_page(title="Rollback First", main="Origin", author=target)
    top = _target_edits(page, target, ["Second"])

    with pytest.raises(RollbackError):
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=top.pk,
        )


def test_rollback_honours_base_revid(user):
    """A stale base revision raises the standard edit conflict and writes nothing."""
    target = _grant_group(make_user(username="conflict-vandal"))
    page = make_page(title="Rollback Conflict", main="Base", author=user)
    first = _target_edits(page, target, ["One"])
    second = _target_edits(page, target, ["Two"])
    assert first.pk != second.pk
    revision_count = Revision.objects.filter(page=page).count()

    with pytest.raises(EditConflict):
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=first.pk,
        )
    assert Revision.objects.filter(page=page).count() == revision_count


def test_rollback_requires_the_rollback_right(user, plain_user):
    """An editor without core.rollback is rejected even with edit rights."""
    _grant_group(plain_user)
    target = _grant_group(make_user(username="rights-vandal"))
    page = make_page(title="Rollback Rights", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])

    with pytest.raises(PermissionDenied):
        rollback_page(
            page_id=page.pk,
            actor=plain_user,
            target_user=target,
            base_revid=top.pk,
        )


def test_blocked_actor_cannot_roll_back(user):
    """An active block denies rollback just like an ordinary edit."""
    actor = _grant_group(make_user(username="blocked-sysop"), "sysop")
    target = _grant_group(make_user(username="blocked-vandal"))
    page = make_page(title="Rollback Blocked", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])
    Block.objects.create(target=actor, blocked_by=user, reason="test")

    with pytest.raises(PermissionDenied):
        rollback_page(
            page_id=page.pk,
            actor=actor,
            target_user=target,
            base_revid=top.pk,
        )


def test_protected_page_requires_the_protection_level(user):
    """Edit protection is enforced for rollback exactly as for editing."""
    actor = _grant_group(make_user(username="autoconfirmed-rollbacker"), "autoconfirmed")
    actor.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="rollback")
    )
    target = _grant_group(make_user(username="protected-vandal"))
    page = make_page(title="Rollback Protected", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=top.pk,
    )

    with pytest.raises(PermissionDenied):
        rollback_page(
            page_id=page.pk,
            actor=actor,
            target_user=target,
            base_revid=top.pk,
        )


def test_deleted_page_cannot_be_rolled_back(user):
    """A deleted page has the same write rejection as edit."""
    target = _grant_group(make_user(username="deleted-vandal"))
    page = make_page(title="Rollback Deleted", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])
    delete_page(page_id=page.pk, author=user, base_revid=top.pk)

    with pytest.raises(PermissionDenied):
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=top.pk,
        )


def test_rollback_missing_page(user):
    """An unknown page raises PageNotFound."""
    target = _grant_group(make_user(username="missing-vandal"))
    with pytest.raises(PageNotFound):
        rollback_page(
            page_id=999999,
            actor=user,
            target_user=target,
            base_revid=1,
        )


def test_bot_right_flags_the_restoring_revision(user):
    """A performer with user.bot creates a bot-flagged rollback revision."""
    actor = _grant_group(make_user(username="rollback-bot"), "sysop")
    actor.user_permissions.add(
        Permission.objects.get(content_type__app_label="user", codename="bot")
    )
    target = _grant_group(make_user(username="bot-vandal"))
    page = make_page(title="Rollback Bot", main="Base", author=user)
    top = _target_edits(page, target, ["Changed"])

    result = rollback_page(
        page_id=page.pk,
        actor=actor,
        target_user=target,
        base_revid=top.pk,
    ).value

    assert result.bot is True


def test_rollback_stays_within_a_query_budget(user):
    """The contiguous walk and write use a bounded number of queries."""
    target = _grant_group(make_user(username="budget-vandal"))
    page = make_page(title="Rollback Budget", main="Base", author=user)
    top = _target_edits(page, target, [f"Edit {index}" for index in range(10)])

    with CaptureQueriesContext(connection) as queries:
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=top.pk,
        )
    # The Echo watcher fan-out adds a constant overhead per rollback.
    assert len(queries) < 80


def test_new_rollback_permission_is_seeded_to_sysop():
    """The migration and seeding expose core.rollback on the sysop group."""
    sysop = Group.objects.get(name="sysop")
    assert sysop.permissions.filter(
        content_type__app_label="core",
        codename="rollback",
    ).exists()


def test_create_page_by_target_alone_has_no_restore_point(user):
    """A page whose only revision is the target's has nothing to restore."""
    target = _grant_group(make_user(username="single-vandal"))
    page = create_page(
        title="Rollback Only Revision",
        main_content="Only",
        author=target,
    ).value
    current_revid = page.current_revision_id
    assert current_revid is not None

    with pytest.raises(RollbackError):
        rollback_page(
            page_id=page.pk,
            actor=user,
            target_user=target,
            base_revid=current_revid,
        )
