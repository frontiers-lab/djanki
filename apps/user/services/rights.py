"""User-group grants, revocation, expiry and current-membership sync."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from django.contrib.auth.models import Group
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext

from apps.core.hooks import emit_operation
from apps.core.permissions import require
from apps.user.exceptions import InvalidUserRights, UserNotFound
from apps.user.models import GroupGrant, WikiUser
from common.utils import actor_name


@dataclass(frozen=True)
class GroupMetadata:
    """Static description of one seeded user group."""

    label: str
    description: str
    implicit: bool = False
    assignable: bool = True
    removable: bool = True


GROUP_METADATA: dict[str, GroupMetadata] = {
    "*": GroupMetadata(
        label="Everyone",
        description="Every visitor, including readers who are not signed in.",
        implicit=True,
        assignable=False,
        removable=False,
    ),
    "user": GroupMetadata(
        label="Users",
        description="Every signed-in account. Read and edit rights.",
        implicit=True,
        assignable=False,
        removable=False,
    ),
    "autoconfirmed": GroupMetadata(
        label="Autoconfirmed users",
        description="Accounts that meet the age and edit-count thresholds.",
        implicit=True,
        assignable=False,
        removable=False,
    ),
    "bot": GroupMetadata(
        label="Bots",
        description="Automated accounts; their edits can be hidden from recent changes.",
    ),
    "sysop": GroupMetadata(
        label="Administrators",
        description=(
            "Delete, protect, block, import and export; patrol new edits; "
            "manage ordinary user groups."
        ),
    ),
    "interface-admin": GroupMetadata(
        label="Interface administrators",
        description="Edit interface messages, site CSS/JS and content models.",
    ),
    "suppress": GroupMetadata(
        label="Suppressors",
        description="Hide revisions and deleted material from readers.",
    ),
    "bureaucrat": GroupMetadata(
        label="Bureaucrats",
        description=(
            "Grant and revoke user groups, including administrators, interface "
            "administrators, suppressors and other bureaucrats."
        ),
    ),
}
"""Group descriptions shown by Special:UserRights and Special:ListGroupRights."""

ASSIGNABLE_GROUPS = frozenset(
    name for name, metadata in GROUP_METADATA.items() if metadata.assignable
)
"""Groups an administrator may grant or revoke through the rights service."""

PRIVILEGED_GROUPS = frozenset({"sysop", "bureaucrat", "interface-admin", "suppress"})
"""Groups only bureaucrats may grant or revoke."""


def actor_can_manage_group(actor, name: str) -> bool:
    """Return whether ``actor`` may add or remove the group ``name``.

    Administrators manage ordinary groups (currently bots). Privileged groups —
    administrators, bureaucrats, interface administrators and suppressors — are
    reserved for bureaucrats. Superusers bypass the group check.
    """
    metadata = GROUP_METADATA.get(name)
    if metadata is None or not metadata.assignable:
        return False
    if getattr(actor, "is_superuser", False):
        return True
    if name in PRIVILEGED_GROUPS:
        return bool(getattr(actor, "pk", None) and actor.groups.filter(name="bureaucrat").exists())
    return True


def _group_or_error(name: str) -> Group:
    """Return the seeded group named ``name`` or raise ``InvalidUserRights``."""
    try:
        return Group.objects.get(name=name)
    except Group.DoesNotExist as exc:
        raise InvalidUserRights(f"The group '{name}' does not exist.") from exc


def _validate_assignable(name: str, *, removing: bool = False) -> None:
    """Reject unknown, implicit or non-removable group names."""
    metadata = GROUP_METADATA.get(name)
    if metadata is None:
        raise InvalidUserRights(f"The group '{name}' is not managed by this wiki.")
    if not metadata.assignable or (removing and not metadata.removable):
        raise InvalidUserRights(f"The group '{name}' cannot be changed here.")


def _active_grant(user, group: Group) -> GroupGrant | None:
    """Return the active grant for ``(user, group)``, if any."""
    return GroupGrant.active_for(user).filter(group=group).first()


def grant_group(
    *,
    user,
    group_name: str,
    granted_by,
    expires_at=None,
    reason: str = "",
) -> GroupGrant:
    """Grant ``group_name`` to ``user`` and ensure current membership.

    An existing active grant is updated in place (its expiry or reason changed);
    otherwise a new history row is written. Permission checks belong to
    ``change_user_groups``; this function is the low-level write used inside its
    transaction.

    Raises:
        InvalidUserRights: If the group cannot be assigned or the expiry is past.
    """
    _validate_assignable(group_name)
    if expires_at is not None and expires_at <= timezone.now():
        raise InvalidUserRights("The expiry must be in the future.")
    group = _group_or_error(group_name)
    grant = _active_grant(user, group)
    if grant is not None:
        grant.expires_at = expires_at
        grant.reason = reason
        grant.save(update_fields=["expires_at", "reason"])
    else:
        grant = GroupGrant.objects.create(
            user=user,
            group=group,
            granted_by=granted_by,
            granted_by_name=actor_name(granted_by),
            expires_at=expires_at,
            reason=reason,
        )
    user.groups.add(group)
    return grant


def revoke_group(
    *,
    user,
    group_name: str,
    revoked_by,
    reason: str = "",
) -> int:
    """Revoke ``group_name`` from ``user`` and remove current membership.

    Returns:
        The number of grant rows revoked. A group assigned outside this service has
        no grant row; its membership is still removed and the count is ``0``.
    """
    _validate_assignable(group_name, removing=True)
    group = _group_or_error(group_name)
    now = timezone.now()
    revoked = (
        GroupGrant.active_for(user)
        .filter(group=group)
        .update(
            revoked_at=now,
            revoked_by=revoked_by,
            revoked_by_name=actor_name(revoked_by),
            revoke_reason=reason,
        )
    )
    user.groups.remove(group)
    return revoked


def sync_user_groups(user) -> dict[str, list[str]]:
    """Reconcile Django group membership with active grants.

    Groups that have grant history but no active grant are removed. Groups
    assigned outside this service (no grant history at all) are left alone, so
    admin-assigned groups survive. Returns the added and removed group names.
    """
    if not getattr(user, "pk", None):
        return {"added": [], "removed": []}

    active = set(GroupGrant.active_for(user).values_list("group__name", flat=True))
    history = set(GroupGrant.objects.filter(user=user).values_list("group__name", flat=True))
    current = set(user.groups.values_list("name", flat=True))

    desired = (current - (history - active)) | active
    added = sorted(desired - current)
    removed = sorted(current - desired)
    if added:
        user.groups.add(*Group.objects.filter(name__in=added))
    if removed:
        user.groups.remove(*Group.objects.filter(name__in=removed))
    return {"added": added, "removed": removed}


def sync_expired_grants(user, now=None) -> bool:
    """Remove ``user``'s memberships whose grants have expired, if any.

    Called on every authenticated request (middleware and the token/bot/OAuth
    authenticators) so a temporary grant stops working when it expires, not
    only at the next login inside a long-lived session. Returns whether any
    expired grant was found; the user's cached permission sets are dropped so
    ``has_perm`` re-reads group membership in the same request.
    """
    if not getattr(user, "pk", None) or not getattr(user, "is_authenticated", False):
        return False
    moment = now or timezone.now()
    # Only an expired grant whose group the user still belongs to needs sync;
    # the expired history row itself stays, so checking it alone would
    # re-sync on every request forever.
    expired = GroupGrant.objects.filter(
        user=user,
        revoked_at__isnull=True,
        expires_at__isnull=False,
        expires_at__lte=moment,
        group__in=user.groups.all(),
    ).exists()
    if not expired:
        return False
    sync_user_groups(user)
    for cache_attr in ("_perm_cache", "_user_perm_cache", "_group_perm_cache"):
        if hasattr(user, cache_attr):
            delattr(user, cache_attr)
    return True


def expire_group_grants(now=None) -> int:
    """Re-sync every user whose grant has just expired.

    MediaWiki writes no log entry when a grant expires, and neither does this
    function: it only removes stale membership. Returns the number of users
    synchronized.
    """
    moment = now or timezone.now()
    user_ids = list(
        GroupGrant.objects.filter(
            revoked_at__isnull=True,
            expires_at__isnull=False,
            expires_at__lte=moment,
        )
        .values_list("user_id", flat=True)
        .distinct()
    )
    for user in WikiUser.objects.filter(pk__in=user_ids):
        sync_user_groups(user)
    return len(user_ids)


def _validate_target_and_actor(target, actor) -> None:
    """Reject missing or deleted targets.

    Self-changes are allowed: an administrator may grant or revoke their own
    membership of groups they can manage. Privileged groups stay reserved for
    bureaucrats through :func:`actor_can_manage_group`, and removing the last
    bureaucrat stays refused in :func:`change_user_groups`.
    """
    if not getattr(target, "pk", None):
        raise UserNotFound()
    if getattr(target, "is_deleted", False):
        raise InvalidUserRights("Deleted accounts cannot be changed.")


def _is_last_active_bureaucrat(target) -> bool:
    """Return whether ``target`` is the only active bureaucrat."""
    if not target.groups.filter(name="bureaucrat").exists():
        return False
    return (
        WikiUser.objects.filter(groups__name="bureaucrat", is_active=True, is_deleted=False)
        .exclude(pk=target.pk)
        .count()
        == 0
    )


def change_user_groups(
    *,
    target,
    actor,
    add: Iterable[str] = (),
    remove: Iterable[str] = (),
    reason: str = "",
    expires_at=None,
) -> dict[str, Any]:
    """Apply a set of group additions and removals as one audited change.

    Requires ``user.change_user_rights``. Self-changes are allowed for groups the
    actor can manage (privileged groups still need a bureaucrat), implicit groups
    cannot be assigned, and the last active bureaucrat cannot be removed.

    Returns:
        The updated state from :func:`user_rights_state`.
    """
    require(actor, "change_user_rights")
    _validate_target_and_actor(target, actor)

    additions = {name.strip() for name in add if name and name.strip()}
    removals = {name.strip() for name in remove if name and name.strip()}
    if additions & removals:
        raise InvalidUserRights("A group cannot be added and removed at once.")
    for name in additions:
        _validate_assignable(name)
    for name in removals:
        _validate_assignable(name, removing=True)
    for name in additions | removals:
        if not actor_can_manage_group(actor, name):
            raise InvalidUserRights(f"Only bureaucrats can change the '{name}' group.")
    if "bureaucrat" in removals and _is_last_active_bureaucrat(target):
        raise InvalidUserRights("You cannot remove the last bureaucrat.")

    with transaction.atomic():
        for name in sorted(removals):
            revoke_group(user=target, group_name=name, revoked_by=actor, reason=reason)
        for name in sorted(additions):
            grant_group(
                user=target,
                group_name=name,
                granted_by=actor,
                expires_at=expires_at,
                reason=reason,
            )
        sync_user_groups(target)
        emit_operation(
            "user.rights_changed",
            target_type="user",
            target_id=target.pk,
            actor=actor,
            target_title=target.get_username(),
            reason=reason,
            details={
                "added": sorted(additions),
                "removed": sorted(removals),
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
            },
        )
    return user_rights_state(target)


def user_rights_state(user) -> dict[str, Any]:
    """Return groups, active grants, permissions and implicit groups for ``user``."""
    groups = list(user.groups.order_by("name"))
    active_grants = GroupGrant.active_for(user)
    grants = {
        grant.group.name: {
            "granted_at": grant.granted_at,
            "expires_at": grant.expires_at,
            "granted_by_name": grant.granted_by_name,
            "reason": grant.reason,
        }
        for grant in active_grants
    }
    all_permissions = sorted(user.get_all_permissions() if getattr(user, "pk", None) else set())
    implicit = ["*"]
    if getattr(user, "is_authenticated", False):
        implicit.append("user")
    if any(group.name == "autoconfirmed" for group in groups):
        implicit.append("autoconfirmed")
    return {
        "user_id": user.pk,
        "username": user.get_username(),
        "groups": [group.name for group in groups],
        "group_labels": [
            (
                gettext(GROUP_METADATA[group.name].label)
                if group.name in GROUP_METADATA
                else group.name
            )
            for group in groups
        ],
        "implicit_groups": implicit,
        "grants": grants,
        "permissions": all_permissions,
    }


def assignable_group_options(actor=None) -> list[dict[str, Any]]:
    """Return metadata for the groups ``actor`` may change.

    With no actor, every assignable group is returned; the browser passes the
    signed-in administrator so privileged groups stay hidden from non-bureaucrats.
    """
    options = []
    for name in sorted(ASSIGNABLE_GROUPS):
        if actor is not None and not actor_can_manage_group(actor, name):
            continue
        metadata = GROUP_METADATA[name]
        options.append(
            {
                "name": name,
                "label": gettext(metadata.label),
                "description": gettext(metadata.description),
                "removable": metadata.removable,
            }
        )
    return options
