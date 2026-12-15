"""Block and unblock services for users, IP addresses and IP ranges."""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import NoReturn

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.exceptions import InvalidTitle
from apps.core.hooks import emit_operation
from apps.core.namespaces import is_known_namespace, namespace_registry
from apps.core.permissions import require
from apps.core.services.hooks_helpers import emit_block_before_create, emit_block_before_lift
from apps.core.titles import normalize_title
from apps.user.exceptions import BlockNotFound, InvalidBlock
from apps.user.models import AuthEvent, UserSession
from apps.user.models.block import (
    BLOCKABLE_ACTIONS,
    Block,
    BlockRestriction,
)
from apps.user.services.sessions import revoke_all_sessions
from common.hooks import HookVeto
from common.utils import actor_name

_RESTRICTION_KINDS = frozenset({"action", "page", "namespace"})

_AUTOBLOCK_HARD_MAX_IPS = 50
"""Hard ceiling on derived IP blocks regardless of the configured count."""

_AUTOBLOCK_SCAN_MULTIPLIER = 20
"""How many recent audit/session rows to scan per wanted distinct address."""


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


def _normalize_action_restriction(value: object) -> str:
    """Return a whitelisted block action name or raise ``InvalidBlock``."""
    action = str(value).strip().casefold()
    if action not in BLOCKABLE_ACTIONS:
        allowed = ", ".join(sorted(BLOCKABLE_ACTIONS))
        raise InvalidBlock(f"Unknown block action {value!r}; expected one of {allowed}")
    return action


def _normalize_namespace_restriction(value: object) -> str:
    """Return a known namespace id rendered as text or raise ``InvalidBlock``.

    Numeric ids and configured namespace names (case-insensitive, underscores and
    spaces folded) are accepted so REST, MediaWiki and the web form can share the
    same service validation.
    """
    if isinstance(value, bool):
        raise InvalidBlock("Namespace restrictions must name a namespace")
    if isinstance(value, int):
        namespace = value
    else:
        text = str(value).strip()
        if not text:
            raise InvalidBlock("Namespace restrictions must not be empty")
        if text.lstrip("-").isdigit():
            namespace = int(text)
        else:
            folded = text.casefold().replace("_", " ")
            matches = [
                number
                for number, definition in namespace_registry().items()
                if definition["name"] and definition["name"].casefold() == folded
            ]
            if len(matches) != 1:
                raise InvalidBlock(f"Unknown namespace: {text}")
            namespace = matches[0]
    if not is_known_namespace(namespace):
        raise InvalidBlock(f"Unknown namespace: {namespace}")
    return str(namespace)


def _normalize_page_restriction(value: object) -> str:
    """Return the normalized title key for a page restriction."""
    raw = str(value).strip()
    if not raw:
        raise InvalidBlock("Page restrictions must not be empty")
    try:
        return normalize_title(raw).key
    except InvalidTitle as exc:
        raise InvalidBlock(f"Invalid page restriction {raw!r}: {exc.message}") from exc


def _normalize_restrictions(
    restrictions: Sequence[dict | tuple] | None,
) -> list[tuple[str, str]]:
    """Validate and canonicalize partial-block restrictions.

    ``None`` means a sitewide block and returns an empty list. A supplied sequence
    must be non-empty, contain only ``{"kind", "value"}`` mappings or two-item
    pairs, and may not repeat a ``(kind, value)`` pair (the database also enforces
    that uniqueness).

    Raises:
        InvalidBlock: If the sequence is empty or a kind/value is unknown, empty or
            duplicated.
    """
    if restrictions is None:
        return []
    if isinstance(restrictions, (str, bytes)) or len(restrictions) == 0:
        raise InvalidBlock("A partial block requires at least one restriction")

    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in restrictions:
        if isinstance(item, Mapping):
            kind = item.get("kind")
            value = item.get("value")
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            kind, value = item
        else:
            raise InvalidBlock("Each restriction must be a {kind, value} mapping or a pair")
        if kind is None or value is None:
            raise InvalidBlock("Each restriction requires both kind and value")

        kind_text = str(kind).strip().casefold()
        if kind_text not in _RESTRICTION_KINDS:
            allowed = ", ".join(sorted(_RESTRICTION_KINDS))
            raise InvalidBlock(f"Unknown restriction kind {kind!r}; expected one of {allowed}")
        if kind_text == "action":
            normalized = _normalize_action_restriction(value)
        elif kind_text == "page":
            normalized = _normalize_page_restriction(value)
        else:
            normalized = _normalize_namespace_restriction(value)

        pair = (kind_text, normalized)
        if pair in seen:
            raise InvalidBlock(f"Duplicate block restriction: {kind_text}:{normalized}")
        seen.add(pair)
        pairs.append(pair)
    return pairs


def _target_info(block: Block) -> tuple[str, object, int | None, str]:
    """Return ``(target_type, hook_target, target_id, display)`` for a block row."""
    target = block.target
    if target is not None and block.target_id is not None:
        return "user", target, target.pk, target.get_username()
    if block.target_ip:
        return "ip", block.target_ip, None, block.target_ip
    return "ip_range", block.target_range, None, block.target_range


def _normalize_ip(value: object) -> str | None:
    """Return canonical text for a valid IP address, or ``None``."""
    if value is None:
        return None
    try:
        return str(ipaddress.ip_address(str(value)))
    except ValueError:
        return None


def _autoblock_settings() -> tuple[int, int]:
    """Return ``(lookback_hours, max_ips)`` with a hard ceiling on the count.

    The settings are normalised here so a zero or negative value disables the
    feature instead of accidentally scanning without a bound.
    """
    lookback = max(0, int(getattr(settings, "DJANKI_AUTOBLOCK_LOOKBACK_HOURS", 24)))
    count = max(0, int(getattr(settings, "DJANKI_AUTOBLOCK_MAX_IPS", 5)))
    return lookback, min(count, _AUTOBLOCK_HARD_MAX_IPS)


def recent_ips_for_user(user, *, now=None) -> list[str]:
    """Return recently observed distinct IPs for ``user``, most recent first.

    The private ``AuthEvent`` and ``UserSession`` projections are the source of
    truth, with the denormalized ``WikiUser.last_used_ip`` as the first value.
    The scan is bounded by ``DJANKI_AUTOBLOCK_LOOKBACK_HOURS`` and
    ``DJANKI_AUTOBLOCK_MAX_IPS`` (with a hard ceiling), so placing a block cannot
    walk an account's full history. Invalid, empty and duplicate values are
    discarded. Rows are private audit data and are never exposed by this helper.
    """
    if not getattr(user, "pk", None):
        return []
    moment = now or timezone.now()
    lookback_hours, max_ips = _autoblock_settings()
    if lookback_hours == 0 or max_ips == 0:
        return []
    since = moment - timedelta(hours=lookback_hours)
    scan_limit = max_ips * _AUTOBLOCK_SCAN_MULTIPLIER

    found: list[str] = []
    seen: set[str] = set()

    def remember(value: object) -> bool:
        """Append one normalized address and report whether the list is full."""
        address = _normalize_ip(value)
        if address is not None and address not in seen:
            seen.add(address)
            found.append(address)
        return len(found) >= max_ips

    if remember(getattr(user, "last_used_ip", None)):
        return found[:max_ips]

    event_ips = (
        AuthEvent.objects.filter(
            user=user,
            ip_address__isnull=False,
            created_at__gte=since,
        )
        .order_by("-created_at")
        .values_list("ip_address", flat=True)[:scan_limit]
    )
    for value in event_ips:
        if remember(value):
            return found[:max_ips]

    session_ips = (
        UserSession.objects.filter(
            user=user,
            ip_address__isnull=False,
            last_seen_at__gte=since,
        )
        .order_by("-last_seen_at")
        .values_list("ip_address", flat=True)[:scan_limit]
    )
    for value in session_ips:
        if remember(value):
            break
    return found[:max_ips]


def _has_active_autoblock(*, source: Block, ip: str, now) -> bool:
    """Return whether ``source`` already has an active derived block for ``ip``."""
    return (
        Block.objects.filter(
            autoblock_source=source,
            target_ip=ip,
            is_deleted=False,
            unblocked_at__isnull=True,
            start_at__lte=now,
        )
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .exists()
    )


def _create_autoblock(*, source: Block, ip: str) -> Block:
    """Insert one soft IP block derived from an active autoblock source."""
    restrictions = [(row.kind, row.value) for row in source.restrictions.all()]
    return _place_block(
        target_ip=ip,
        blocked_by=source.blocked_by,
        reason=source.reason,
        expires_at=source.expires_at,
        autoblock=True,
        soft=True,
        no_create=source.no_create,
        noemail=source.noemail,
        autoblock_source=source,
        restrictions=restrictions,
    )


def derive_autoblocks_for_source(
    source: Block,
    *,
    ips: Sequence[str] | None = None,
    now=None,
) -> list[Block]:
    """Create missing soft IP blocks for a user block that requested autoblock.

    ``source`` must be an active user-targeted block with ``autoblock=True``;
    otherwise nothing is written. With ``ips=None`` the bounded recent-IP helper
    supplies the addresses. Every derived row inherits the source reason, expiry,
    flags and restrictions, is soft (reads stay allowed) and points at ``source``
    so lifting the source lifts it too. An existing active derived row for the
    same source and address is reused instead of duplicated; this also makes a
    later call from the request middleware idempotent.
    """
    moment = now or timezone.now()
    if source.target_id is None or not source.autoblock or not source.is_active:
        return []
    if ips is None:
        ips = recent_ips_for_user(source.target, now=moment)
    normalized = list(
        dict.fromkeys(address for address in (_normalize_ip(ip) for ip in ips) if address)
    )[:_AUTOBLOCK_HARD_MAX_IPS]
    created: list[Block] = []
    with transaction.atomic():
        for ip in normalized:
            if _has_active_autoblock(source=source, ip=ip, now=moment):
                continue
            created.append(_create_autoblock(source=source, ip=ip))
    return created


def maintain_autoblocks(user, *, current_ip: str | None = None, now=None) -> list[Block]:
    """Derive subsequent-IP autoblocks after an authenticated address change.

    Request middleware calls this only when ``WikiUser.record_last_used_ip``
    reports a change. Active user-targeted blocks with ``autoblock=True`` are the
    only sources, so shared or institutional addresses are blocked only when a
    moderator explicitly requested an autoblock on that block. The current
    request address is considered first, then the bounded recent history. Returns
    the rows created by this call.
    """
    if not getattr(user, "pk", None):
        return []
    moment = now or timezone.now()
    sources = [block for block in Block.active_for(user) if block.autoblock]
    if not sources:
        return []
    ips = recent_ips_for_user(user, now=moment)
    address = _normalize_ip(current_ip)
    if address is not None:
        ips = list(dict.fromkeys([address, *ips]))
        _lookback, max_ips = _autoblock_settings()
        ips = ips[:max_ips] if max_ips else []
    created: list[Block] = []
    for source in sources:
        created.extend(derive_autoblocks_for_source(source, ips=ips, now=moment))
    return created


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
    restrictions: Sequence[dict | tuple] | None = None,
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

    ``restrictions`` turns the block into a partial block (ADR 0035): ``None`` means
    sitewide, while a non-empty sequence of ``{"kind", "value"}`` mappings or
    ``(kind, value)`` pairs restricts the listed actions, page titles or namespaces.
    ``hide_user`` cannot be combined with partial restrictions because hiding is a
    sitewide privacy action.
    """
    require(blocked_by, "block")
    if target.pk == getattr(blocked_by, "pk", None):
        raise InvalidBlock("You cannot block yourself")
    if getattr(target, "is_deleted", False):
        raise InvalidBlock("Cannot block a deleted user")
    _validate_expiry(expires_at)
    if hide_user:
        _require_hide_permission(blocked_by)
    normalized_restrictions = _normalize_restrictions(restrictions)
    if normalized_restrictions and hide_user:
        raise InvalidBlock("hide_user cannot be combined with partial block restrictions")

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
            restrictions=normalized_restrictions,
        )
        if autoblock:
            # Cover every recently observed address, not just last_used_ip. The
            # helper enforces the lookback/count bounds and creates no rows when
            # the source block did not request autoblock.
            derive_autoblocks_for_source(block)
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
    restrictions: Sequence[dict | tuple] | None = None,
) -> Block:
    """Create a block against an IP address or CIDR range.

    Ranges accept MediaWiki-style width bounds: IPv4 ``/16`` or narrower, IPv6
    ``/64`` or narrower. Requires the ``user.block_user`` permission. ``noemail``
    is recorded for parity but only matters for authenticated accounts; ``hide_user``
    and ``allow_usertalk`` are account-only and intentionally absent here.
    ``restrictions`` follows :func:`block_user`; action restrictions are enforced
    for anonymous requests by the IP middleware, while page and namespace
    restrictions need an authenticated permission check.

    Raises:
        InvalidBlock: If neither or both of ``ip``/``range`` are given, if the
            value is not a valid address/CIDR, the expiry is in the past, or the
            restrictions are invalid.
    """
    require(blocked_by, "block")
    _validate_expiry(expires_at)
    if (ip is None) == (range is None):
        raise InvalidBlock("Provide exactly one of target_ip or target_range")
    normalized_restrictions = _normalize_restrictions(restrictions)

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
                restrictions=normalized_restrictions,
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
        restrictions=normalized_restrictions,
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
    restrictions: Sequence[tuple[str, str]] | None = None,
) -> Block:
    """Insert one block row (and its restriction rows) inside a transaction.

    ``restrictions`` must already be normalized by :func:`_normalize_restrictions`;
    the rows are written in the same outer transaction so a block is never visible
    as sitewide before its restrictions land.
    """
    restriction_pairs = list(restrictions or [])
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
        if restriction_pairs:
            BlockRestriction.objects.bulk_create(
                [
                    BlockRestriction(block=block, kind=kind, value=value)
                    for kind, value in restriction_pairs
                ]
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
                "restrictions": [
                    {"kind": kind, "value": value} for kind, value in restriction_pairs
                ],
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
            Block.objects.select_for_update(of=("self",))
            .select_related("target")
            .filter(pk=block_id)
            .first()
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
