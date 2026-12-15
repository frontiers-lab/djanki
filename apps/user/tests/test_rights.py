"""Tests for group grants, expiry and the rights service."""

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.utils import timezone

from apps.special.models import OperationLog
from apps.user.exceptions import InvalidUserRights
from apps.user.models import GroupGrant
from apps.user.services.accounts import register_user
from apps.user.services.rights import (
    assignable_group_options,
    change_user_groups,
    expire_group_grants,
    sync_user_groups,
    user_rights_state,
)
from apps.user.services.system_users import (
    DEFAULT_USERNAME,
    MAINTENANCE_USERNAME,
    ensure_system_users,
)

pytestmark = pytest.mark.django_db
User = get_user_model()


def test_grant_and_revoke_write_history_and_membership(user, plain_user):
    """A grant adds membership and a revoke removes it while keeping history."""
    state = change_user_groups(
        target=plain_user,
        actor=user,
        add=["sysop"],
        reason="trusted",
    )

    assert "sysop" in state["groups"]
    assert plain_user.groups.filter(name="sysop").exists()
    grant = GroupGrant.objects.get(user=plain_user, group__name="sysop")
    assert grant.is_active is True
    assert OperationLog.objects.filter(event="user.rights_changed").exists()

    change_user_groups(target=plain_user, actor=user, remove=["sysop"], reason="done")
    grant.refresh_from_db()
    assert grant.revoked_at is not None
    assert not plain_user.groups.filter(name="sysop").exists()


def test_sync_removes_expired_grants_but_keeps_unmanaged_groups(user, plain_user):
    """Expired grants stop granting; groups assigned outside the service survive."""
    grant = GroupGrant.objects.create(
        user=plain_user,
        group=Group.objects.get(name="sysop"),
        granted_by=user,
    )
    plain_user.groups.add(Group.objects.get(name="sysop"))
    unmanaged = Group.objects.get(name="interface-admin")
    plain_user.groups.add(unmanaged)

    GroupGrant.objects.filter(pk=grant.pk).update(expires_at=timezone.now() - timedelta(days=1))
    sync_user_groups(plain_user)

    assert not plain_user.groups.filter(name="sysop").exists()
    assert plain_user.groups.filter(name="interface-admin").exists()


def test_expire_group_grants_sweeps_affected_users(user, plain_user):
    """The command helper re-syncs users whose grant has expired."""
    GroupGrant.objects.create(
        user=plain_user,
        group=Group.objects.get(name="bot"),
        granted_by=user,
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    plain_user.groups.add(Group.objects.get(name="bot"))

    assert expire_group_grants() == 1
    assert not plain_user.groups.filter(name="bot").exists()


def test_self_change_allowed_and_last_bureaucrat_is_refused(user, plain_user):
    """Self-changes are allowed for manageable groups; the last bureaucrat stays."""
    state = change_user_groups(target=user, actor=user, add=["sysop"])
    assert "sysop" in state["groups"]

    change_user_groups(target=plain_user, actor=user, add=["bureaucrat"])
    with pytest.raises(InvalidUserRights):
        change_user_groups(target=plain_user, actor=user, remove=["bureaucrat"])


def test_rights_state_reports_implicit_and_assignable_groups(user, plain_user):
    """The state payload describes grants and implicit groups."""
    change_user_groups(target=plain_user, actor=user, add=["sysop"])
    state = user_rights_state(plain_user)

    assert "sysop" in state["groups"]
    assert "user" in state["implicit_groups"]
    assert "core.edit_page" in state["permissions"]
    assert state["grants"]["sysop"]["granted_by_name"] == user.username


def test_sync_command_reports_and_applies_expiry(user, plain_user):
    """The management command is the cron entry point for expired grants."""
    GroupGrant.objects.create(
        user=plain_user,
        group=Group.objects.get(name="bot"),
        granted_by=user,
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    plain_user.groups.add(Group.objects.get(name="bot"))
    output = StringIO()

    call_command("sync_user_rights", stdout=output)

    assert "Synchronized 1 user(s)." in output.getvalue()
    assert not plain_user.groups.filter(name="bot").exists()


def test_grant_rejects_unknown_or_implicit_groups(user, plain_user):
    """Implicit groups are not assignable and unknown names are rejected."""
    with pytest.raises(InvalidUserRights):
        change_user_groups(target=plain_user, actor=user, add=["user"])
    with pytest.raises(InvalidUserRights):
        change_user_groups(target=plain_user, actor=user, add=["wizard"])


def test_group_options_follow_the_actor_tier(user, plain_user):
    """Administrators see ordinary groups; bureaucrats see privileged ones."""
    from tests.factories import make_user

    administrator = make_user(username="rights-admin")
    administrator.groups.add(Group.objects.get(name="sysop"))
    bureaucrat = make_user(username="rights-bureaucrat")
    bureaucrat.groups.add(Group.objects.get(name="bureaucrat"))

    admin_groups = {option["name"] for option in assignable_group_options(administrator)}
    bureaucrat_groups = {option["name"] for option in assignable_group_options(bureaucrat)}

    assert "bot" in admin_groups
    assert not ({"sysop", "bureaucrat", "interface-admin", "suppress"} & admin_groups)
    assert {"sysop", "bureaucrat", "interface-admin", "suppress"} <= bureaucrat_groups


def test_administrator_cannot_change_privileged_groups(plain_user):
    """The service rejects a sysop grant even when the form is bypassed."""
    from tests.factories import make_user

    administrator = make_user(username="rights-admin-service")
    administrator.groups.add(Group.objects.get(name="sysop"))

    with pytest.raises(InvalidUserRights):
        change_user_groups(target=plain_user, actor=administrator, add=["sysop"])
    assert not plain_user.groups.filter(name="sysop").exists()

    change_user_groups(target=plain_user, actor=administrator, add=["bot"])
    assert plain_user.groups.filter(name="bot").exists()


def test_bureaucrat_can_change_privileged_groups(plain_user):
    """A bureaucrat can grant an administrator group."""
    from tests.factories import make_user

    bureaucrat = make_user(username="rights-bureaucrat-service")
    bureaucrat.groups.add(Group.objects.get(name="bureaucrat"))

    change_user_groups(target=plain_user, actor=bureaucrat, add=["sysop"])

    assert plain_user.groups.filter(name="sysop").exists()


def test_first_registration_becomes_bureaucrat():
    """A fresh wiki promotes its first live account so it is never locked out."""
    first = register_user(username="first-account", password="long-enough-password")

    assert first.groups.filter(name="bureaucrat").exists()
    grant = GroupGrant.objects.get(user=first, group__name="bureaucrat")
    assert grant.granted_by_name == MAINTENANCE_USERNAME


def test_bootstrap_command_promotes_the_first_active_account():
    """The maintenance command fixes an existing wiki with no bureaucrat."""
    from tests.factories import make_user

    first = make_user(username="existing-first")
    output = StringIO()

    call_command("bootstrap_bureaucrat", stdout=output)

    assert first.groups.filter(name="bureaucrat").exists()
    assert "Promoted existing-first" in output.getvalue()
    grant = GroupGrant.objects.get(user=first, group__name="bureaucrat")
    assert grant.granted_by_name == MAINTENANCE_USERNAME


def test_create_and_promote_command_creates_a_bureaucrat():
    """create_and_promote creates the account and attributes the grant."""

    call_command(
        "create_and_promote",
        "created-admin",
        password="long-enough-password",
        bureaucrat=True,
        stdout=StringIO(),
    )

    created = User.objects.get(username="created-admin")
    assert created.groups.filter(name="bureaucrat").exists()
    assert GroupGrant.objects.filter(
        user=created,
        granted_by_name=MAINTENANCE_USERNAME,
    ).exists()


def test_system_users_are_inactive_and_have_no_password():
    """Maintenance and default identities exist but cannot authenticate."""
    users = ensure_system_users()

    assert set(users) == {MAINTENANCE_USERNAME, DEFAULT_USERNAME}
    for user in users.values():
        assert user.is_active is False
        assert user.has_usable_password() is False
