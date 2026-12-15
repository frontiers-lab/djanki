"""Page protection services: structured levels and the change log."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from common.hooks import HookVeto
from common.utils import actor_name
from apps.core.constants import ProtectionAction, ProtectionLevel
from apps.core.exceptions import ContentValidationError, HookVetoed, PageNotFound
from apps.core.hooks import emit_operation
from apps.core.models.page import Page
from apps.core.models.protection import PageProtection, ProtectionLog
from apps.core.permissions import require
from apps.core.services.hooks_helpers import emit_protection_before_change
from apps.core.services.revisions import edit_conflict
from apps.core.services.results import WriteResult
from apps.core.services.tags import validated_tag_names


def protect_page(
    *,
    page_id: int,
    author,
    protection: dict[str, str],
    base_revid: int | None = None,
    reason: str = "",
    expires_at=None,
    cascade: bool = False,
    expiries: dict[str, datetime | None] | None = None,
    cascades: dict[str, bool] | None = None,
    tags: Sequence[str] | None = None,
) -> WriteResult[Page]:
    """Update structured page protection rows and append a change log.

    ``protection`` maps an action (``edit``/``move``/``delete``/``create``) to a level
    (``open``/``autoconfirmed``/``sysop``). ``expires_at``/``cascade`` are the shared
    defaults for every action in the request; ``expiries``/``cascades`` override them
    per action so an editor that displays each row separately never rewrites a
    differing expiry or cascade flag it did not touch. ``None`` expiry means
    indefinite. ``tags`` are recorded on the operation-log details because protection
    writes no revision.

    ``protection.change`` fires once per requested action immediately before its
    row is created, updated or deleted; a listener may raise ``HookVeto`` to abort
    the whole change. A veto surfaces as :class:`~apps.core.exceptions.HookVetoed`.
    """
    if not isinstance(protection, dict):
        raise ContentValidationError("protection must be an object")
    allowed_actions = {action.value for action in ProtectionAction}
    allowed_levels = {level.value for level in ProtectionLevel}
    changed = False
    for action, level in protection.items():
        if action not in allowed_actions:
            raise ContentValidationError(f"Unknown protection action: {action}")
        if level not in allowed_levels:
            raise ContentValidationError(f"Unknown protection level: {level}")
    if expires_at is not None and expires_at <= timezone.now():
        raise ContentValidationError("expires_at must be in the future")
    for action, expiry in (expiries or {}).items():
        if action not in allowed_actions:
            raise ContentValidationError(f"Unknown protection action: {action}")
        if expiry is not None and expiry <= timezone.now():
            raise ContentValidationError("expires_at must be in the future")
    for action in cascades or {}:
        if action not in allowed_actions:
            raise ContentValidationError(f"Unknown protection action: {action}")

    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc
        require(author, "protect", page)
        if base_revid is not None and page.current_revision_id != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)
        tag_names = validated_tag_names(tags, actor=author)

        for action, level in protection.items():
            action_expires = (expiries or {}).get(action, expires_at)
            action_cascade = (cascades or {}).get(action, cascade)
            try:
                emit_protection_before_change(
                    page_id=page.pk,
                    actor=author,
                    action=action,
                    level=level,
                    expires_at=action_expires,
                    cascade=action_cascade,
                    reason=reason,
                )
            except HookVeto as exc:
                raise HookVetoed(str(exc) or None) from exc
            existing = (
                PageProtection.objects.select_for_update().filter(page=page, action=action).first()
            )
            if existing is not None and existing.is_active:
                old_level = existing.level
                old_expires = existing.expires_at
                old_cascade = existing.cascade
            else:
                old_level = ProtectionLevel.OPEN
                old_expires = None
                old_cascade = False

            if level == ProtectionLevel.OPEN:
                if existing is not None:
                    existing.delete()
            elif existing is None:
                PageProtection.objects.create(
                    page=page,
                    action=action,
                    level=level,
                    cascade=action_cascade,
                    expires_at=action_expires,
                    set_by=author,
                    set_by_name=actor_name(author),
                    reason=reason,
                )
            else:
                existing.level = level
                existing.cascade = action_cascade
                existing.expires_at = action_expires
                existing.set_by = author
                existing.set_by_name = actor_name(author)
                existing.set_at = timezone.now()
                existing.reason = reason
                existing.save(
                    update_fields=[
                        "level",
                        "cascade",
                        "expires_at",
                        "set_by",
                        "set_by_name",
                        "set_at",
                        "reason",
                    ]
                )

            if old_level != level or old_expires != action_expires or old_cascade != action_cascade:
                changed = True
                ProtectionLog.objects.create(
                    page=page,
                    action=action,
                    old_level=old_level,
                    new_level=level,
                    old_cascade=old_cascade,
                    new_cascade=action_cascade if level != ProtectionLevel.OPEN else False,
                    expires_at=action_expires,
                    reason=reason,
                    changed_by=author,
                    changed_by_name=actor_name(author),
                    revision=page.current_revision,
                )

        if changed:
            emit_operation(
                "page.protected",
                target_type="page",
                target_id=page.pk,
                actor=author,
                target_title=page.primary_title or "",
                reason=reason,
                details={
                    "protection": protection,
                    "cascade": cascade,
                    "cascades": cascades or {},
                    "expires_at": expires_at.isoformat() if expires_at is not None else None,
                    "expiries": {
                        action: expiry.isoformat() if expiry is not None else None
                        for action, expiry in (expiries or {}).items()
                    },
                    "tags": tag_names,
                },
            )
        page.save(update_fields=["updated_at"])
        return WriteResult(page)
