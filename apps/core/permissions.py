"""Global and object-level permission checks."""

from __future__ import annotations

from dataclasses import dataclass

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
    "edit_content_model": "core.edit_content_model",
    "upload": "file.upload_file",
    "move_file": "file.move_file",
    "maintenance": "core.run_maintenance",
    "block": "user.block_user",
    "unblock": "user.unblock_user",
    "hide_user": "user.hide_user",
    "change_user_rights": "user.change_user_rights",
    "send_email": "user.send_email",
    "manage_change_tags": "core.manage_change_tags",
    "apply_change_tags": "core.apply_change_tags",
    "manage_site_config": "core.manage_site_config",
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
    "movefile": "file.move_file",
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
    "managesiteconfig": "core.manage_site_config",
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
    """Return the blocks currently applying to ``user`` as a list.

    Restrictions are prefetched because partial blocks are now evaluated in the
    permission path; this keeps the check at two queries regardless of the number
    of active rows.
    """
    if not getattr(user, "pk", None):
        return []
    from apps.user.models.block import Block

    return list(Block.active_for(user).prefetch_related("restrictions"))


def _block_has_restrictions(block) -> bool:
    """Return whether ``block`` is partial without re-querying a prefetched relation."""
    return bool(block.restrictions.all())


def _is_creation_path(
    action: str,
    page,
    title: str | None,
    namespace: int | None,
    title_key: str | None,
) -> bool:
    """Return whether a page-less check describes creation of a new page.

    ``create_page`` passes the already-normalized title/namespace/key through
    ``can()``; that context lets a ``create`` action restriction or a page/namespace
    restriction deny the new page even though no ``Page`` row exists yet.
    """
    return (
        page is None
        and action == "edit"
        and (title is not None or namespace is not None or title_key is not None)
    )


def _restriction_matches(
    restriction,
    action_values: set[str],
    page,
    title_key: str | None,
    namespace: int | None,
) -> bool:
    """Return whether one partial-block restriction covers the requested action."""
    if restriction.kind == "action":
        return restriction.value in action_values
    if restriction.kind == "page":
        key = getattr(page, "canonical_title_key", None) if page is not None else title_key
        return bool(key) and restriction.value == key
    if restriction.kind == "namespace":
        page_namespace = getattr(page, "namespace", None) if page is not None else namespace
        return page_namespace is not None and restriction.value == str(page_namespace)
    return False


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

    Reads are never restricted by a block. A block with no restriction rows is
    sitewide and behaves exactly as before ADR 0035: every non-read action is
    denied, ``send_email`` is governed by ``noemail``, and the own-``User talk:``
    edit exception applies only when every active block sets ``allow_usertalk``.
    A sitewide block overrides partial ones.

    A partial block (at least one restriction row) denies only actions, pages and
    namespaces named by its restrictions. Multiple active partial blocks union
    their restrictions. On the creation path (``page is None`` with a title or
    namespace supplied) an ``edit`` restriction also covers ``create`` and page and
    namespace restrictions are matched against the intended title. ``send_email``
    is denied by either ``noemail`` or an ``email`` action restriction.

    The talk-page exception is deliberately narrow: it grants only editing the
    user's own ``User talk:`` page, and only when every active block allows it, so
    a stale permissive row cannot override a newer restrictive block.
    """
    if action == "read":
        return None
    blocks = _active_blocks_for(user)
    if not blocks:
        return None

    own_talk = action == "edit" and _own_user_talk_title(user, page, namespace, title, title_key)
    if action == "send_email":
        if any(block.noemail for block in blocks):
            return "email"
        if any(
            restriction.kind == "action" and restriction.value == "email"
            for block in blocks
            if _block_has_restrictions(block)
            for restriction in block.restrictions.all()
        ):
            return "email"
        return None

    if any(not _block_has_restrictions(block) for block in blocks):
        # A sitewide block overrides every partial block.
        if own_talk:
            return None if all(block.allow_usertalk for block in blocks) else "blocked"
        return "blocked"

    creation = _is_creation_path(action, page, title, namespace, title_key)
    if creation:
        action_values = {"edit", "create"}
    elif action == "move_file":
        # A partial block on "move" also covers moving files.
        action_values = {"move_file", "move"}
    else:
        action_values = {action}
    matched = any(
        _restriction_matches(restriction, action_values, page, title_key, namespace)
        for block in blocks
        for restriction in block.restrictions.all()
    )
    if not matched:
        return None
    if own_talk and all(block.allow_usertalk for block in blocks):
        return None
    return "blocked"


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

    required_level, _direct = _required_protection_level(page, action)
    return _meets_level(user, required_level)


@dataclass(frozen=True)
class AccessDenial:
    """A structured explanation for a failed :func:`can` check.

    Browser surfaces use this to choose a friendly page and the right links;
    API callers keep the plain ``PermissionDenied`` envelope. ``block`` is the
    active :class:`~apps.user.models.block.Block` that denied the action when one
    applies, so the page can show its reason without another lookup.
    """

    reason: str
    """One of ``anonymous``, ``inactive``, ``blocked``, ``permission``,
    ``interface``, ``deleted``, ``protection``, ``cascading`` or ``read``."""
    required_level: str | None = None
    """The protection level that was not met, for ``protection``/``cascading``."""
    block: object | None = None
    """The active block row behind a ``blocked`` denial, when available."""


_PROTECTION_PRIORITY = {
    ProtectionLevel.OPEN: 0,
    ProtectionLevel.AUTOCONFIRMED: 1,
    ProtectionLevel.SYSOP: 2,
}


def _required_protection_level(page, action: str) -> tuple[str, bool]:
    """Return ``(level, direct)`` for the strongest protection on ``page``.

    ``direct`` is false when the strongest requirement comes only from
    protection inherited through a transcluded template, which lets the browser
    page explain cascading protection separately from a direct row.
    """
    direct = page.protection_level(action)
    inherited = cascading_protection_levels(page, action)
    levels = (direct, *inherited)
    required = max(levels, key=_PROTECTION_PRIORITY.__getitem__)
    return required, _PROTECTION_PRIORITY[direct] >= _PROTECTION_PRIORITY[required]


def denial(
    user,
    action: str,
    page=None,
    *,
    title: str | None = None,
    namespace: int | None = None,
    title_key: str | None = None,
) -> AccessDenial | None:
    """Return why ``user`` may not perform ``action``, or ``None`` when allowed.

    This mirrors :func:`can` branch for branch so browser views can explain a
    denial without guessing. It is only called on the failure path, after a view
    has already decided to show an error, because the blocked branch fetches the
    active rows again to attach a human-readable reason. ``title``,
    ``namespace`` and ``title_key`` describe a page that does not exist yet.
    """
    if action not in PERMISSION_MAP:
        raise ValueError(f"Unknown action: {action}")

    if action == "read":
        return None if _can_read(user, page) else AccessDenial("read")

    if not _is_authenticated(user):
        return AccessDenial("anonymous")
    if getattr(user, "is_deleted", False) or not getattr(user, "is_active", True):
        return AccessDenial("inactive")

    if block_restriction(
        user,
        action,
        page,
        title=title,
        namespace=namespace,
        title_key=title_key,
    ):
        blocks = _active_blocks_for(user)
        sitewide = next(
            (block for block in blocks if not block.restrictions.all()),
            blocks[0] if blocks else None,
        )
        return AccessDenial("blocked", block=sitewide)

    if not (getattr(user, "is_superuser", False) or _has_perm(user, PERMISSION_MAP[action])):
        return AccessDenial("interface" if action == "edit_interface" else "permission")

    if page is None:
        return None

    if page.namespace == MEDIAWIKI and not (
        _is_superuser(user) or _has_perm(user, "core.edit_interface")
    ):
        return AccessDenial("interface")

    if page.is_deleted and action not in ("delete", "restore"):
        return AccessDenial("deleted")

    required, direct = _required_protection_level(page, action)
    if _meets_level(user, required):
        return None
    return AccessDenial("protection" if direct else "cascading", required_level=required)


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
