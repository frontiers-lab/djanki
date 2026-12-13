"""Global and object-level permission checks."""

from __future__ import annotations

from apps.core.constants import ProtectionLevel
from apps.core.exceptions import PermissionDenied
from apps.core.namespaces import MEDIAWIKI
from apps.core.projections import cascading_protection_levels

PERMISSION_MAP = {
    "read": "core.read",
    "edit": "core.edit_page",
    "move": "core.move_page",
    "delete": "core.delete_page",
    "restore": "core.delete_page",
    "protect": "core.protect_page",
    "suppress": "core.suppress_page",
    "patrol": "core.patrol_revision",
    "autopatrol": "core.autopatrol_revision",
    "rollback": "core.rollback",
    "import": "core.import_data",
    "export": "core.export_data",
    "edit_interface": "core.edit_interface",
    "upload": "file.upload_file",
    "move_file": "core.move_page",
    "block": "user.block_user",
    "unblock": "user.unblock_user",
    "change_user_rights": "user.change_user_rights",
    "send_email": "user.send_email",
    "manage_change_tags": "core.manage_change_tags",
    "apply_change_tags": "core.apply_change_tags",
}

MW_RIGHTS = {
    "read": "core.read",
    "edit": "core.edit_page",
    "move": "core.move_page",
    "delete": "core.delete_page",
    "protect": "core.protect_page",
    "suppressrevision": "core.suppress_page",
    "patrol": "core.patrol_revision",
    "autopatrol": "core.autopatrol_revision",
    "rollback": "core.rollback",
    "import": "core.import_data",
    "export": "core.export_data",
    "upload": "file.upload_file",
    "movefile": "core.move_page",
    "block": "user.block_user",
    "unblock": "user.unblock_user",
    "userrights": "user.change_user_rights",
    "sendemail": "user.send_email",
    "bot": "user.bot",
    "editinterface": "core.edit_interface",
    "editcontentmodel": "core.edit_content_model",
    "managechangetags": "core.manage_change_tags",
    "applychangetags": "core.apply_change_tags",
    "changetags": "core.apply_change_tags",
}


def _is_authenticated(user) -> bool:
    return bool(getattr(user, "is_authenticated", False))


def _has_perm(user, permission: str) -> bool:
    return _is_authenticated(user) and user.has_perm(permission)


def _in_group(user, name: str) -> bool:
    return _is_authenticated(user) and user.groups.filter(name=name).exists()


# What a user must hold for a protection level to apply to them. Extending levels
# means adding an entry here (or replacing group checks with permission checks at a
# migration point), not editing the enforcement branch below.
LEVEL_REQUIREMENTS: dict[str, tuple[str, str]] = {
    ProtectionLevel.SYSOP: ("group", "sysop"),
    ProtectionLevel.AUTOCONFIRMED: ("group", "autoconfirmed"),
}


def _meets_level(user, level: str) -> bool:
    """Return whether ``user`` satisfies the requirement of a protection level."""
    requirement = LEVEL_REQUIREMENTS.get(level)
    if requirement is None:
        return True
    kind, name = requirement
    if kind == "group":
        return _is_superuser(user) or _in_group(user, name)
    return True


def _is_superuser(user) -> bool:
    return bool(getattr(user, "is_superuser", False))


def can_view_deleted(user) -> bool:
    """Return whether ``user`` may see deleted and suppressed pages in listings."""
    return _is_authenticated(user) and (
        _is_superuser(user)
        or _has_perm(user, "core.delete_page")
        or _has_perm(user, "core.suppress_page")
    )


def can_review_suppressed(user) -> bool:
    """Return whether ``user`` may see revisions suppressed for review."""
    return bool(
        _is_superuser(user) or (_is_authenticated(user) and _has_perm(user, "core.suppress_page"))
    )


def _can_read(user, page) -> bool:
    from apps.core.models.site import SiteConfig

    if not _is_authenticated(user):
        if not SiteConfig.get_solo().anonymous_read:
            return False
    else:
        if getattr(user, "is_deleted", False) or not getattr(user, "is_active", True):
            return False
        if not (getattr(user, "is_superuser", False) or _has_perm(user, "core.read")):
            return False

    if page is None:
        return True

    if page.is_suppressed and not can_review_suppressed(user):
        return False

    if page.is_deleted and not can_view_deleted(user):
        return False

    if page.current_revision_id and page.current_revision.suppressed:
        if not _is_authenticated(user):
            return False
        if not (getattr(user, "is_superuser", False) or _has_perm(user, "core.suppress_page")):
            return False

    return True


def can(user, action: str, page=None) -> bool:
    """Return whether ``user`` may perform ``action``, optionally on ``page``."""
    if action not in PERMISSION_MAP:
        raise ValueError(f"Unknown action: {action}")

    if action == "read":
        return _can_read(user, page)

    if not _is_authenticated(user):
        return False
    if getattr(user, "is_deleted", False) or not getattr(user, "is_active", True):
        return False
    if getattr(user, "is_currently_blocked", False):
        return False

    if not (getattr(user, "is_superuser", False) or _has_perm(user, PERMISSION_MAP[action])):
        return False

    if page is None:
        return True

    if page.namespace == MEDIAWIKI and not (
        _is_superuser(user) or _has_perm(user, "core.edit_interface")
    ):
        # Interface messages and site CSS/JS are code-like content. Editing,
        # moving, protecting or deleting them needs the interface right in
        # addition to the action right, matching MediaWiki's editinterface gate.
        return False

    if page.is_deleted and action not in ("delete", "restore"):
        return False

    levels = (page.protection_level(action), *cascading_protection_levels(page, action))
    priority = {
        ProtectionLevel.OPEN: 0,
        ProtectionLevel.AUTOCONFIRMED: 1,
        ProtectionLevel.SYSOP: 2,
    }
    required_level = max(levels, key=priority.__getitem__)
    return _meets_level(user, required_level)


def can_reuse_current_content(user, page) -> bool:
    """Return whether ``user`` may build a new revision from ``page``'s current content.

    Suppressing the current revision removes it from every read path. An ordinary
    editor must therefore not be able to copy that content into a new, visible
    revision; callers who may suppress already see it and may republish it.
    """
    current = getattr(page, "current_revision", None)
    if current is None or not current.suppressed:
        return True
    return _is_superuser(user) or _has_perm(user, "core.suppress_page")


def require(user, action: str, page=None) -> None:
    """Raise ``PermissionDenied`` unless ``user`` may perform ``action``."""
    if not can(user, action, page):
        raise PermissionDenied(
            details={
                "action": action,
                "page_id": getattr(page, "pk", None),
            }
        )
