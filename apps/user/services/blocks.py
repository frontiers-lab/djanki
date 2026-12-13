"""Block and unblock services for users, IP addresses and IP ranges."""

from __future__ import annotations

import ipaddress
from typing import NoReturn

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.hooks import emit_operation
from apps.core.permissions import require
from apps.core.services.hooks_helpers import emit_block_before_create, emit_block_before_lift
from apps.user.exceptions import BlockNotFound, InvalidBlock
from apps.user.models.block import Block
from apps.user.services.sessions import revoke_all_sessions
from common.hooks import HookVeto
from common.utils import actor_name


def _validate_expiry(expires_at) -> None:
    """Reject expiries in the past."""
    if expires_at is not None and expires_at <= timezone.now():
        raise InvalidBlock("expires_at must be in the future")


def _raise_for_veto(exc: HookVeto) -> NoReturn:
    """Translate a plugin veto into the user-facing block error."""
    message = str(exc) or "The block change was refused by a plugin"
    raise InvalidBlock(message) from exc


def _require_hide_permission(user) -> None:
    """Reject ``hide_user`` unless the actor holds ``user.hide_user``."""
    if getattr(user, "is_superuser", False):
        return
    if not user.has_perm("user.hide_user"):
        raise InvalidBlock("You may not hide users from block logs and listings")


def _target_info(block: Block) -> tuple[str, object, int | None, str]:
    """Return ``(target_type, hook_target, target_id, display)`` for a block row."""
    target = block.target
    if target is not None and block.target_id is not None:
        return "user", target, target.pk, target.get_username()
    if block.target_ip:
        return "ip", block.target_ip, None, block.target_ip
    return "ip_range", block.target_range, None, block.target_range


def block_user(
    *,
    target,
    blocked_by,
    reason: str = "",
    expires_at=None,
    autoblock: bool = False,
    no_create: bool = False,
    noemail: bool = True,
    allow_usertalk: bool = False,
    hide_user: bool = False,
    revoke_sessions: bool | None = None,
) -> Block:
    """Create a block for user ``target``.

    ``expires_at=None`` means an indefinite block. Past expiries and self-blocks are
    rejected. Requires the ``user.block_user`` permission. ``noemail`` defaults to
    True so a new block keeps the historical "blocked users cannot email" rule;
    passing False restores email. ``allow_usertalk`` lets the target edit its own
    ``User talk:`` page. ``hide_user`` requires ``user.hide_user`` and redacts the
    username from operation-log rows. ``revoke_sessions=None`` follows
    ``DJANKI_REVOKE_SESSIONS_ON_BLOCK``; otherwise the flag decides whether the
    target's active sessions are revoked with the block.
    """
    require(blocked_by, "block")
    if target.pk == getattr(blocked_by, "pk", None):
        raise InvalidBlock("You cannot block yourself")
    if getattr(target, "is_deleted", False):
        raise InvalidBlock("Cannot block a deleted user")
    _validate_expiry(expires_at)
    if hide_user:
        _require_hide_permission(blocked_by)

    with transaction.atomic():
        block = _place_block(
            target=target,
            blocked_by=blocked_by,
            reason=reason,
            expires_at=expires_at,
            autoblock=autoblock,
            no_create=no_create,
            noemail=noemail,
            allow_usertalk=allow_usertalk,
            hide_user=hide_user,
        )
        if autoblock and target.last_used_ip:
            ip = str(ipaddress.ip_address(target.last_used_ip))
            _place_block(
                target_ip=ip,
                blocked_by=blocked_by,
                reason=reason,
                expires_at=expires_at,
                autoblock=True,
                no_create=no_create,
                soft=True,
                noemail=noemail,
                autoblock_source=block,
            )
        should_revoke = (
            settings.DJANKI_REVOKE_SESSIONS_ON_BLOCK if revoke_sessions is None else revoke_sessions
        )
        if should_revoke:
            revoke_all_sessions(target, actor=blocked_by, reason="blocked")
        return block


def block_ip(
    *,
    blocked_by,
    reason: str = "",
    expires_at=None,
    ip: str | None = None,
    range: str | None = None,
    autoblock: bool = False,
    soft: bool = False,
    no_create: bool = False,
    noemail: bool = True,
) -> Block:
    """Create a block against an IP address or CIDR range.

    Ranges accept MediaWiki-style width bounds: IPv4 ``/16`` or narrower, IPv6
    ``/64`` or narrower. Requires the ``user.block_user`` permission. ``noemail``
    is recorded for parity but only matters for authenticated accounts; ``hide_user``
    and ``allow_usertalk`` are account-only and intentionally absent here.

    Raises:
        InvalidBlock: If neither or both of ``ip``/``range`` are given, if the
            value is not a valid address/CIDR, or the expiry is in the past.
    """
    require(blocked_by, "block")
    _validate_expiry(expires_at)
    if (ip is None) == (range is None):
        raise InvalidBlock("Provide exactly one of target_ip or target_range")

    try:
        if ip is not None:
            normalized_ip = str(ipaddress.ip_address(ip))
            return _place_block(
                target_ip=normalized_ip,
                blocked_by=blocked_by,
                reason=reason,
                expires_at=expires_at,
                autoblock=autoblock,
                soft=soft,
                no_create=no_create,
                noemail=noemail,
            )
        if range is None:  # unreachable after the guard above; keeps types honest
            raise InvalidBlock("Provide exactly one of target_ip or target_range")
        normalized_range = Block.normalize_range(range)
    except ValueError as exc:
        raise InvalidBlock(str(exc)) from exc

    return _place_block(
        target_range=normalized_range,
        blocked_by=blocked_by,
        reason=reason,
        expires_at=expires_at,
        autoblock=autoblock,
        soft=soft,
        no_create=no_create,
        noemail=noemail,
    )


def _place_block(
    *,
    blocked_by,
    reason: str = "",
    expires_at=None,
    autoblock: bool = False,
    soft: bool = False,
    no_create: bool = False,
    noemail: bool = True,
    allow_usertalk: bool = False,
    hide_user: bool = False,
    target=None,
    target_ip: str | None = None,
    target_range: str | None = None,
    autoblock_source: Block | None = None,
) -> Block:
    """Insert one block row for any target kind inside a transaction."""
    if target is not None:
        target_type = "user"
        target_id = target.pk
        target_title = target.get_username()
        hook_target: object = target
    elif target_ip is not None:
        target_type = "ip"
        target_id = None
        target_title = target_ip
        hook_target = target_ip
    else:
        target_type = "ip_range"
        target_id = None
        target_title = target_range or ""
        hook_target = target_range or ""

    with transaction.atomic():
        try:
            emit_block_before_create(
                actor=blocked_by,
                target=hook_target,
                target_type=target_type,
                reason=reason,
                expires_at=expires_at,
                autoblock=autoblock,
            )
        except HookVeto as exc:
            _raise_for_veto(exc)
        block = Block.objects.create(
            target=target,
            target_ip=target_ip,
            target_range=target_range or "",
            blocked_by=blocked_by,
            blocked_by_name=actor_name(blocked_by),
            reason=reason,
            expires_at=expires_at,
            autoblock=autoblock,
            soft=soft,
            no_create=no_create,
            noemail=noemail,
            allow_usertalk=allow_usertalk,
            hide_user=hide_user,
            autoblock_source=autoblock_source,
        )
        emit_operation(
            "user.blocked",
            target_type=target_type,
            target_id=None if hide_user else target_id,
            actor=blocked_by,
            target_title="(hidden)" if hide_user else target_title,
            reason=reason,
            details={
                "block_id": block.pk,
                "expires_at": expires_at.isoformat() if expires_at is not None else None,
                "autoblock": autoblock,
                "soft": soft,
                "no_create": no_create,
                "noemail": noemail,
                "allow_usertalk": allow_usertalk,
                "hide_user": hide_user,
                "autoblock_source_id": autoblock_source.pk if autoblock_source else None,
            },
        )
        return block


def unblock_user(*, target, unblocked_by, reason: str = "") -> int:
    """Lift every currently active block for user ``target``.

    Returns:
        The number of blocks that were lifted.

    Requires the ``user.unblock_user`` permission. ``block.lift`` may veto the
    change before any row is updated.
    """
    require(unblocked_by, "unblock")
    now = timezone.now()
    with transaction.atomic():
        active = list(Block.active_for(target))
        if not active:
            return 0
        block_ids = [block.pk for block in active]
        hidden = any(block.hide_user for block in active)
        try:
            emit_block_before_lift(
                actor=unblocked_by,
                target=target,
                target_type="user",
                reason=reason,
            )
        except HookVeto as exc:
            _raise_for_veto(exc)
        lifted = Block.objects.filter(pk__in=block_ids).update(
            unblocked_at=now,
            unblocked_by=unblocked_by,
            unblocked_by_name=actor_name(unblocked_by),
            unblock_reason=reason,
        )
        derived_blocks = Block.objects.filter(
            autoblock_source_id__in=block_ids,
            unblocked_at__isnull=True,
            is_deleted=False,
            start_at__lte=now,
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        derived_lifted = derived_blocks.update(
            unblocked_at=now,
            unblocked_by=unblocked_by,
            unblocked_by_name=actor_name(unblocked_by),
            unblock_reason=reason,
        )
        total_lifted = lifted + derived_lifted
        emit_operation(
            "user.unblocked",
            target_type="user",
            target_id=None if hidden else target.pk,
            actor=unblocked_by,
            target_title="(hidden)" if hidden else target.get_username(),
            reason=reason,
            details={"blocks_lifted": total_lifted},
        )
        return total_lifted


def unblock_block(*, block_id: int, unblocked_by, reason: str = "") -> int:
    """Lift exactly one active block by primary key, plus its derived autoblocks.

    Validates that the row exists and is still active. Emits the same
    ``user.unblocked`` operation event shape as the target-wide helpers, redacting
    the username when the row has ``hide_user``. Requires ``user.unblock_user``.

    Raises:
        BlockNotFound: If ``block_id`` does not exist.
        InvalidBlock: If the row is already inactive, or a ``block.lift`` hook vetoes.
    """
    require(unblocked_by, "unblock")
    now = timezone.now()
    with transaction.atomic():
        block = (
            Block.objects.select_for_update().select_related("target").filter(pk=block_id).first()
        )
        if block is None:
            raise BlockNotFound(details={"block_id": block_id})
        if not block.is_active:
            raise InvalidBlock("That block is not active")
        target_type, hook_target, target_id, display = _target_info(block)
        hidden = bool(block.hide_user and target_type == "user")
        try:
            emit_block_before_lift(
                actor=unblocked_by,
                target=hook_target,
                target_type=target_type,
                reason=reason,
            )
        except HookVeto as exc:
            _raise_for_veto(exc)

        lifted = Block.objects.filter(pk=block.pk, unblocked_at__isnull=True).update(
            unblocked_at=now,
            unblocked_by=unblocked_by,
            unblocked_by_name=actor_name(unblocked_by),
            unblock_reason=reason,
        )
        derived_blocks = Block.objects.filter(
            autoblock_source_id=block.pk,
            unblocked_at__isnull=True,
            is_deleted=False,
            start_at__lte=now,
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        derived_lifted = derived_blocks.update(
            unblocked_at=now,
            unblocked_by=unblocked_by,
            unblocked_by_name=actor_name(unblocked_by),
            unblock_reason=reason,
        )
        total_lifted = lifted + derived_lifted
        emit_operation(
            "user.unblocked",
            target_type=target_type,
            target_id=None if hidden else target_id,
            actor=unblocked_by,
            target_title="(hidden)" if hidden else display,
            reason=reason,
            details={"blocks_lifted": total_lifted, "block_id": block.pk},
        )
        return total_lifted


def unblock_ip(
    *,
    unblocked_by,
    reason: str = "",
    ip: str | None = None,
    range: str | None = None,
) -> int:
    """Lift every active block covering an IP address or an exact CIDR range.

    Returns:
        The number of blocks that were lifted.

    Requires the ``user.unblock_user`` permission. ``block.lift`` may veto the
    change before any row is updated.
    """
    require(unblocked_by, "unblock")
    if (ip is None) == (range is None):
        raise InvalidBlock("Provide exactly one of target_ip or target_range")
    now = timezone.now()
    with transaction.atomic():
        try:
            if ip is not None:
                target_type = "ip"
                target_title = str(ipaddress.ip_address(ip))
                queryset = Block.objects.filter(
                    target__isnull=True,
                    target_ip=target_title,
                    unblocked_at__isnull=True,
                    is_deleted=False,
                    start_at__lte=now,
                )
            else:
                if range is None:  # unreachable after the guard above
                    raise InvalidBlock("Provide exactly one of target_ip or target_range")
                target_type = "ip_range"
                target_title = Block.normalize_range(range)
                queryset = Block.objects.filter(
                    target__isnull=True,
                    target_range=target_title,
                    unblocked_at__isnull=True,
                    is_deleted=False,
                    start_at__lte=now,
                )
        except ValueError as exc:
            raise InvalidBlock(str(exc)) from exc
        queryset = queryset.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        block_ids = list(queryset.values_list("pk", flat=True))
        if not block_ids:
            return 0
        try:
            emit_block_before_lift(
                actor=unblocked_by,
                target=target_title,
                target_type=target_type,
                reason=reason,
            )
        except HookVeto as exc:
            _raise_for_veto(exc)
        lifted = Block.objects.filter(pk__in=block_ids).update(
            unblocked_at=now,
            unblocked_by=unblocked_by,
            unblocked_by_name=actor_name(unblocked_by),
            unblock_reason=reason,
        )
        emit_operation(
            "user.unblocked",
            target_type=target_type,
            target_id=None,
            actor=unblocked_by,
            target_title=target_title,
            reason=reason,
            details={"blocks_lifted": lifted},
        )
        return lifted


def active_blocks(target):
    """Return the blocks currently applying to user ``target``."""
    return Block.active_for(target)
