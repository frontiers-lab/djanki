"""Global and object-level permission checks."""

from __future__ import annotations

from apps.core.constants import ProtectionLevel
from apps.core.exceptions import InvalidTitle, PermissionDenied
from apps.core.namespaces import MEDIAWIKI, USER_TALK
from apps.core.projections import cascading_protection_levels
from apps.core.titles import normalize_title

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
    "hide_user": "user.hide_user",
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
    "hideuser": "user.hide_user",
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


def can_view_hidden_users(user) -> bool:
    """Return whether ``user`` may see usernames redacted by ``hide_user`` blocks."""
    return _is_superuser(user) or (_is_authenticated(user) and _has_perm(user, "user.hide_user"))


def can_view_hidden_block(user, block) -> bool:
    """Return whether ``user`` may see the target of ``block``.

    A normal hidden block is redacted for callers without ``user.hide_user``. The
    target always sees its own block, and the permission bypasses redaction. Hidden
    flags on non-user targets are not meaningful, so those rows are never redacted.
    """
    if not getattr(block, "hide_user", False):
        return True
    if not _is_authenticated(user):
        return False
    target_id = getattr(block, "target_id", None)
    if target_id is not None and target_id == getattr(user, "pk", None):
        return True
    return can_view_hidden_users(user)


def _active_blocks_for(user) -> list:
    """Return the blocks currently applying to ``user`` as a list."""
    if not getattr(user, "pk", None):
        return []
    from apps.user.models.block import Block

    return list(Block.active_for(user))


def _own_user_talk_title(user, page, namespace, title, title_key=None) -> bool:
    """Return whether the target title is the user's own ``User talk:`` page.

    ``page`` takes precedence when supplied; the comparison uses the page's
    canonical binding key instead of re-parsing a display title. Pages without an
    active primary title (for example during creation) fall back to the optional
    ``namespace``/``title`` pair, parsed exactly once. A parsed namespace other
    than ``USER_TALK`` is rejected so a prefixed or colon-bearing display title
    cannot impersonate the talk page.
    """
    if page is not None:
        if getattr(page, "namespace", None) != USER_TALK:
            return False
        key = getattr(page, "canonical_title_key", None)
        if not key:
            return False
    else:
        if namespace != USER_TALK or not title:
            return False
        if title_key is not None:
            key = title_key
        else:
            try:
                parsed = normalize_title(str(title), USER_TALK)
            except InvalidTitle:
                return False
            if parsed.namespace != USER_TALK:
                return False
            key = parsed.key
    username = user.get_username() if hasattr(user, "get_username") else ""
    if not username:
        return False
    try:
        username_title = normalize_title(str(username), USER_TALK)
    except InvalidTitle:
        return False
    if username_title.namespace != USER_TALK:
        return False
    return key == username_title.key


def block_restriction(
    user,
    action: str,
    page=None,
    *,
    title=None,
    namespace=None,
    title_key=None,
) -> str | None:
    """Return the active-block restriction that denies ``action``, or ``None``.

    Reads are never restricted by a block. ``send_email`` is denied only when an
    active block sets ``noemail``; every other action is denied while blocked,
    except editing the user's own ``User talk:`` page when every active block
    allows it. The exception is deliberately narrow: it does not grant creation
    of other pages, moves, deletes or edits to another user's talk page. Multiple
    active rows are unioned conservatively: any restriction applies, and the
    talk-page exception requires unanimity so a stale permissive row cannot
    override a newer restrictive block.
    """
    if action == "read":
        return None
    blocks = _active_blocks_for(user)
    if not blocks:
        return None
    if action == "send_email":
        return "email" if any(block.noemail for block in blocks) else None
    if action == "edit" and _own_user_talk_title(
        user, page, namespace, title, title_key
    ):
        return None if all(block.allow_usertalk for block in blocks) else "blocked"
    return "blocked"


def can(
    user,
    action: str,
    page=None,
    *,
    title: str | None = None,
    namespace: int | None = None,
    title_key: str | None = None,
) -> bool:
    """Return whether ``user`` may perform ``action``, optionally on ``page``.

    ``title``/``namespace``/``title_key`` describe a page that does not exist yet,
    so the blocked-user talk-page exception can be evaluated on the creation path.
    """
    if action not in PERMISSION_MAP:
        raise ValueError(f"Unknown action: {action}")

    if action == "read":
        return _can_read(user, page)

    if not _is_authenticated(user):
        return False
    if getattr(user, "is_deleted", False) or not getattr(user, "is_active", True):
        return False
    if block_restriction(
        user,
        action,
        page,
        title=title,
        namespace=namespace,
        title_key=title_key,
    ):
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


def require(
    user,
    action: str,
    page=None,
    *,
    title: str | None = None,
    namespace: int | None = None,
    title_key: str | None = None,
) -> None:
    """Raise ``PermissionDenied`` unless ``user`` may perform ``action``.

    ``title``/``namespace``/``title_key`` describe a page that does not exist yet,
    matching :func:`can`.
    """
    if not can(user, action, page, title=title, namespace=namespace, title_key=title_key):
        raise PermissionDenied(
            details={
                "action": action,
                "page_id": getattr(page, "pk", None),
            }
        )
