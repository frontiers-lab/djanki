"""User and IP blocks with history and expiry."""

from __future__ import annotations

import ipaddress

from django.conf import settings
from django.db import models
from django.db.models import Q, QuerySet
from django.utils import timezone

# Narrowest CIDR masks accepted for range blocks (MediaWiki-compatible bounds).
MIN_IPV4_PREFIXLEN = 16
MIN_IPV6_PREFIXLEN = 64

BLOCKABLE_ACTIONS = frozenset({"edit", "create", "move", "delete", "upload", "email"})
"""Actions a partial block may name in an ``action`` restriction (ADR 0035).

``send_email`` checks map to ``email``; every other action name matches the
``apps.core.permissions.PERMISSION_MAP`` key. ``read`` is deliberately absent:
partial blocks never restrict reading.
"""

WRITE_BLOCK_ACTIONS = frozenset({"edit", "create", "move", "delete", "upload"})
"""Action restrictions that imply a write, used by the anonymous IP-block gate."""


class Block(models.Model):
    """A block against a user account, an IP address or an IP range.

    Blocks are append-only history. An active block is one that has not been lifted,
    has started, has not expired and has not been deleted. Re-blocking a target
    creates another row; ``unblock_user`` lifts every currently active row for that
    target, while ``unblock_block`` lifts one row by id. Exactly one of ``target``
    (user), ``target_ip`` or ``target_range`` is set; the constraint is enforced at
    the database level.

    ``noemail`` (default ``True``), ``allow_usertalk`` and ``hide_user`` are the
    block-parity flags described in ADR 0029.
    """

    target = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="blocks",
        verbose_name="Blocked user",
    )
    target_ip = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    target_range = models.CharField(max_length=50, blank=True, default="", db_index=True)
    autoblock_source = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="derived_ip_blocks",
    )
    blocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="issued_blocks",
        verbose_name="Blocked by",
    )
    blocked_by_name = models.CharField(max_length=150, blank=True, default="")
    reason = models.CharField(max_length=500, blank=True, default="")

    start_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    unblocked_at = models.DateTimeField(null=True, blank=True)
    unblocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="lifted_blocks",
        verbose_name="Unblocked by",
    )
    unblocked_by_name = models.CharField(max_length=150, blank=True, default="")
    unblock_reason = models.CharField(max_length=500, blank=True, default="")

    autoblock = models.BooleanField(default=False)
    soft = models.BooleanField(default=False)
    no_create = models.BooleanField(default=False)
    noemail = models.BooleanField(
        default=True,
        help_text=(
            "Prevent the blocked account from using wiki-mediated email. Defaults to "
            "True so existing sitewide blocks keep their historical behaviour."
        ),
    )
    allow_usertalk = models.BooleanField(
        default=False,
        help_text=(
            "Let a blocked user edit their own User talk: page. Sitewide blocks "
            "remain the default."
        ),
    )
    hide_user = models.BooleanField(
        default=False,
        help_text=(
            "Redact the blocked username from logs and listings for callers "
            "without user.hide_user. Only user-targeted blocks may set it."
        ),
    )
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Block"
        verbose_name_plural = "Blocks"
        ordering = ["-start_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(target__isnull=False, target_ip__isnull=True, target_range="")
                    | models.Q(target__isnull=True, target_ip__isnull=False, target_range="")
                    | models.Q(target__isnull=True, target_ip__isnull=True)
                    & ~models.Q(target_range="")
                ),
                name="block_exactly_one_target",
            ),
        ]
        indexes = [
            models.Index(
                fields=["target", "unblocked_at", "expires_at"],
                name="idx_block_target_active",
            ),
        ]

    def __str__(self):
        state = "active" if self.is_active else "inactive"
        return f"Block {self.pk} on {self.target_label} ({state})"

    @property
    def target_label(self) -> str:
        """Return a human-readable identifier for the blocked target."""
        if self.target_id is not None:
            return f"user:{self.target_id}"
        if self.target_ip:
            return f"ip:{self.target_ip}"
        return f"range:{self.target_range}"

    @property
    def display_target(self) -> str:
        """Return the raw username, IP address or range.

        Read paths that show a target to a person must call
        :meth:`display_target_for` instead; this property intentionally bypasses
        ``hide_user`` redaction and is only used to build the redacted value.
        """
        if self.target_id is not None and self.target is not None:
            return self.target.get_username()
        if self.target_ip:
            return self.target_ip
        return self.target_range

    def display_target_for(self, user) -> str:
        """Return the target visible to ``user``, redacting hidden usernames.

        Every read path that shows a block target should call this method rather
        than :attr:`display_target`, so a caller cannot accidentally bypass the
        ``user.hide_user`` redaction.
        """
        from apps.core.permissions import can_view_hidden_block

        if not can_view_hidden_block(user, self):
            return "(hidden)"
        return self.display_target

    @property
    def is_expired(self) -> bool:
        """Return whether the block has an expiry in the past."""
        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def is_active(self) -> bool:
        """Return whether this block currently applies."""
        now = timezone.now()
        return (
            not self.is_deleted
            and self.unblocked_at is None
            and self.start_at <= now
            and (self.expires_at is None or self.expires_at > now)
        )

    @classmethod
    def active(cls) -> QuerySet["Block"]:
        """Return every block currently in force."""
        now = timezone.now()
        return cls.objects.filter(
            is_deleted=False,
            unblocked_at__isnull=True,
            start_at__lte=now,
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))

    @classmethod
    def active_for(cls, user) -> QuerySet["Block"]:
        """Return the queryset of user-targeted blocks currently applying to ``user``."""
        if not getattr(user, "pk", None):
            return cls.objects.none()
        return cls.active().filter(target=user)

    @classmethod
    def active_blocks_for_ip(cls, ip: str) -> list["Block"]:
        """Return the active single-IP and range blocks covering ``ip``.

        CIDR containment cannot be expressed portably across SQLite and PostgreSQL,
        so candidate rows are fetched with an indexed filter and matched in Python
        with :mod:`ipaddress`. Restrictions are prefetched so a caller can evaluate
        a partial block without a query per row.
        """
        try:
            address = ipaddress.ip_address(str(ip))
        except ValueError:
            return []

        candidates = (
            cls.active()
            .filter(
                target__isnull=True,
            )
            .filter(
                Q(target_ip=str(address)) | ~Q(target_range=""),
            )
            .select_related("autoblock_source")
            .prefetch_related("restrictions")
        )
        matches: list[Block] = []
        for block in candidates:
            if block.target_ip:
                matches.append(block)
                continue
            network = ipaddress.ip_network(block.target_range, strict=False)
            if address.version == network.version and address in network:
                matches.append(block)
        return matches

    @classmethod
    def blocks_account_creation_for_ip(cls, ip: str) -> bool:
        """Return whether an active block for ``ip`` forbids new accounts."""
        return any(block.no_create for block in cls.active_blocks_for_ip(ip))

    @property
    def is_partial(self) -> bool:
        """Return whether this block has at least one partial restriction.

        A block with no restriction rows is sitewide. Callers that already hold a
        queryset should prefetch ``restrictions`` so this property does not query
        once per row.
        """
        return bool(self.restrictions.all())

    @property
    def restriction_summary(self) -> list[dict[str, str]]:
        """Return the block's restrictions as ``{"kind", "value"}`` dictionaries."""
        return [{"kind": row.kind, "value": row.value} for row in self.restrictions.all()]

    def restriction_values(self, kind: str) -> list[str]:
        """Return the values of one restriction ``kind`` in display order."""
        return [row.value for row in self.restrictions.all() if row.kind == kind]

    @classmethod
    def normalize_range(cls, value: str) -> str:
        """Return the canonical CIDR text for a range, validating its width.

        Raises:
            ValueError: If ``value`` is not a CIDR string or is broader than the
                allowed mask bounds.
        """
        network = ipaddress.ip_network(value, strict=False)
        if network.version == 4 and network.prefixlen < MIN_IPV4_PREFIXLEN:
            raise ValueError(f"IPv4 range blocks must be /{MIN_IPV4_PREFIXLEN} or narrower")
        if network.version == 6 and network.prefixlen < MIN_IPV6_PREFIXLEN:
            raise ValueError(f"IPv6 range blocks must be /{MIN_IPV6_PREFIXLEN} or narrower")
        return str(network)


class BlockRestriction(models.Model):
    """One partial-block restriction attached to a :class:`Block`.

    A block with no restriction rows is sitewide. Any rows make it partial and the
    active rows are unioned at evaluation time (ADR 0035). ``value`` stores an
    action name (``edit``/``create``/``move``/``delete``/``upload``/``email``), a
    normalized page-title key, or a namespace id rendered as text.
    """

    class Kind(models.TextChoices):
        """The dimension a restriction applies to."""

        ACTION = "action", "Action"
        PAGE = "page", "Page"
        NAMESPACE = "namespace", "Namespace"

    block = models.ForeignKey(
        Block,
        on_delete=models.CASCADE,
        related_name="restrictions",
        verbose_name="Block",
    )
    kind = models.CharField(max_length=16, choices=Kind.choices)
    value = models.CharField(max_length=255)

    class Meta:
        verbose_name = "Block restriction"
        verbose_name_plural = "Block restrictions"
        ordering = ["kind", "value"]
        constraints = [
            models.UniqueConstraint(
                fields=["block", "kind", "value"],
                name="block_restriction_unique",
            ),
        ]

    def __str__(self) -> str:
        """Return a compact human-readable restriction description."""
        return f"{self.kind}:{self.value}"
