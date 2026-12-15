"""Hashed, revocable bot-password credentials."""

import uuid

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone


class BotCredential(models.Model):
    """A bot user's one-time-issued API password with expiry and revocation."""

    credential_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="bot_credentials",
    )
    name = models.CharField(max_length=80)
    password_hash = models.CharField(max_length=128)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_bot_credentials",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Bot credential"
        verbose_name_plural = "Bot credentials"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["user", "name"], name="uniq_bot_credential_name"),
        ]

    def set_secret(self, secret: str) -> None:
        """Store a password using Django's configured password hasher."""
        self.password_hash = make_password(secret)

    def check_secret(self, secret: str) -> bool:
        """Return whether ``secret`` matches the stored hash."""
        return check_password(secret, self.password_hash)

    @property
    def is_active(self) -> bool:
        """Return whether this credential is not revoked or expired."""
        return self.revoked_at is None and (
            self.expires_at is None or self.expires_at > timezone.now()
        )

    @property
    def status(self) -> str:
        """Return ``active``, ``expired`` or ``revoked`` for display."""
        if self.revoked_at is not None:
            return "revoked"
        return "active" if self.is_active else "expired"

    def __str__(self):
        """Return the credential label without exposing its secret."""
        return f"{self.user.get_username()} — {self.name}"
