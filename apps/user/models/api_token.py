"""One-time-issued API tokens with expiry, last-use tracking and revocation."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class ApiToken(models.Model):
    """A bearer credential presented as ``Authorization: Token <key>``.

    The plaintext key is shown once at creation and stored as-is; it is never
    rendered by list or detail responses. Tokens expire, can be revoked, and track
    their last use so owners can spot stale credentials.
    """

    key = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="api_tokens",
    )
    label = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=120, blank=True)
    created_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        verbose_name = "API token"
        verbose_name_plural = "API tokens"
        ordering = ["-created_at"]

    @property
    def is_active(self) -> bool:
        """Return whether the token is unrevoked, unexpired and owned by a live user."""
        return (
            self.revoked_at is None
            and self.expires_at > timezone.now()
            and self.user.is_active
            and not self.user.is_deleted
        )

    @property
    def status(self) -> str:
        """Return ``active``, ``expired`` or ``revoked`` for display."""
        if self.revoked_at is not None:
            return "revoked"
        return "active" if self.is_active else "expired"

    def __str__(self) -> str:
        """Return the token label without exposing the key."""
        return f"{self.user.get_username()} — {self.label}"
