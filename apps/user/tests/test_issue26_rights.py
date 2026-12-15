"""Regression tests for issue #26 items 5 and 11 (grant expiry, self-rights)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.core.permissions import can
from apps.user.exceptions import InvalidUserRights
from apps.user.models import GroupGrant
from apps.user.services.rights import change_user_groups, sync_expired_grants
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(username: str, *groups: str):
    """Return an account in the named seeded groups."""
    account = make_user(username=username)
    for name in groups:
        account.groups.add(Group.objects.get(name=name))
    return account


def _expire_grant(account, group_name: str, granted_by) -> None:
    """Give ``account`` a grant for ``group_name`` that has already expired."""
    account.groups.add(Group.objects.get(name=group_name))
    GroupGrant.objects.create(
        user=account,
        group=Group.objects.get(name=group_name),
        granted_by=granted_by,
        expires_at=timezone.now() - timedelta(minutes=1),
    )


# 5. Expired grants stop working inside a live session -----------------------


def test_expired_grant_drops_on_next_request_without_relogin(user):
    """A temporary sysop loses the group on the next request, not next login."""
    temp = _member("temp-sysop", "user")
    client = Client()
    client.force_login(temp)
    _expire_grant(temp, "sysop", user)
    assert temp.groups.filter(name="sysop").exists()

    response = client.get("/special/maintenance/")
    assert response.status_code == 403
    assert not temp.groups.filter(name="sysop").exists()
    temp.refresh_from_db()
    assert can(temp, "protect") is False


def test_sync_expired_grants_keeps_active_and_unmanaged_groups(user, plain_user):
    """Only expired-grant memberships are removed."""
    plain_user.groups.add(Group.objects.get(name="bot"))  # unmanaged, no grant row
    _expire_grant(plain_user, "sysop", user)
    assert sync_expired_grants(plain_user) is True
    names = set(plain_user.groups.values_list("name", flat=True))
    assert "sysop" not in names
    assert "bot" in names
    assert sync_expired_grants(plain_user) is False


# 11. Self-authorization -------------------------------------------------------


def test_admin_can_self_grant_manageable_group():
    """A sysop may grant themselves bot (a group sysops manage)."""
    admin = _member("self-admin", "sysop", "user")
    state = change_user_groups(target=admin, actor=admin, add=["bot"], reason="self")
    assert "bot" in state["groups"]
    state = change_user_groups(target=admin, actor=admin, remove=["bot"], reason="undo")
    assert "bot" not in state["groups"]


def test_admin_cannot_self_grant_privileged_group():
    """Privileged groups still require a bureaucrat, even for oneself."""
    admin = _member("self-admin-two", "sysop", "user")
    for group in ("sysop", "bureaucrat", "interface-admin", "suppress"):
        with pytest.raises(InvalidUserRights):
            change_user_groups(target=admin, actor=admin, add=[group])


def test_bureaucrat_can_self_grant_and_last_bureaucrat_is_protected():
    """A bureaucrat may self-grant privileged groups but not remove the last one."""
    bureaucrat = _member("self-bureaucrat", "bureaucrat", "user")
    state = change_user_groups(target=bureaucrat, actor=bureaucrat, add=["sysop"])
    assert "sysop" in state["groups"]
    with pytest.raises(InvalidUserRights):
        change_user_groups(target=bureaucrat, actor=bureaucrat, remove=["bureaucrat"])
    other = _member("second-bureaucrat", "bureaucrat", "user")
    assert other.pk != bureaucrat.pk
    state = change_user_groups(target=bureaucrat, actor=bureaucrat, remove=["bureaucrat"])
    assert "bureaucrat" not in state["groups"]
