"""Deduplication records for protection-expiry notifications."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class ProtectionExpiryKind(models.TextChoices):
    """The two stages at which a protection expiry is announced."""

    SOON = "soon", "Expiring soon"
    EXPIRED = "expired", "Expired"


class ProtectionExpiryNotice(models.Model):
    """One sent notice for ``(protection, kind, expiry, user)``.

    The row exists so a cron-style sweep can run repeatedly without sending the
    same warning twice. ``expires_at`` is the protection's expiry at send time, so
    changing the protection to a new date produces a new, distinct notice.
    """

    protection = models.ForeignKey(
        "core.PageProtection",
        on_delete=models.CASCADE,
        related_name="expiry_notices",
        verbose_name="Protection",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="protection_expiry_notices",
        verbose_name="User",
    )
    kind = models.CharField(max_length=16, choices=ProtectionExpiryKind.choices)
    expires_at = models.DateTimeField()
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Protection expiry notice"
        verbose_name_plural = "Protection expiry notices"
        ordering = ["-sent_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["protection", "kind", "expires_at", "user"],
                name="uniq_protection_expiry_notice",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "-sent_at"], name="idx_protection_notice_user"),
        ]

    def __str__(self) -> str:
        """Return the protection, user and notice stage."""
        return f"{self.protection_id}:{self.kind}:{self.user_id}"
