"""TOTP second-factor enrollment and state for one account (ADR 0064)."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class UserTOTP(models.Model):
    """One account's RFC 6238 TOTP enrollment.

    The base32 ``secret`` is stored as-is because the server must recompute codes
    at sign-in; unlike a password it cannot be one-way hashed. Read access to the
    database or a backup therefore allows minting codes, so the database and its
    backups must be protected like any other credential store. Recovery codes are
    stored only as keyed HMAC-SHA256 digests, and each digest is removed when its
    plaintext code is consumed.

    A row exists while enrollment is in progress (``confirmed_at`` is null) and
    while two-factor authentication is active. Disabling deletes the row.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="totp",
    )
    secret = models.CharField(max_length=64)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    recovery_code_hashes = models.JSONField(default=list, blank=True)
    last_used_step = models.BigIntegerField(
        null=True,
        blank=True,
        help_text="Last accepted TOTP time step, used to reject a replayed code.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User TOTP enrollment"
        verbose_name_plural = "User TOTP enrollments"

    @property
    def is_confirmed(self) -> bool:
        """Return whether enrollment finished and the factor gates sign-in."""
        return self.confirmed_at is not None

    @property
    def recovery_codes_remaining(self) -> int:
        """Return how many unused recovery codes the account still holds."""
        return len(self.recovery_code_hashes or [])

    def __str__(self) -> str:
        """Return the owner and whether the factor is active."""
        state = "enabled" if self.is_confirmed else "pending"
        return f"TOTP for {self.user.get_username()} ({state})"
