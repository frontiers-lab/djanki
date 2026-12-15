"""Private authentication audit events used for throttling and activity lists."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class AuthEvent(models.Model):
    """A security-relevant authentication event.

    Unlike the public ``OperationLog``, these rows are private: they may carry IP
    addresses and session identifiers, so the only read paths are the owner's
    preferences page and the Django admin. ``identifier_hash`` stores a SHA-256 of
    the casefolded identifier so throttle counting never scans raw usernames or
    e-mail addresses. Keys, bot secrets and session keys are never stored here.
    """

    event = models.CharField(max_length=48, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="auth_events",
    )
    username = models.CharField(max_length=150, blank=True)
    identifier_hash = models.CharField(max_length=64, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=512, blank=True)
    device = models.CharField(max_length=120, blank=True)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Auth event"
        verbose_name_plural = "Auth events"
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["event", "identifier_hash", "created_at"],
                name="idx_auth_event_throttle",
            ),
            models.Index(
                fields=["user", "-created_at"],
                name="idx_auth_event_user_time",
            ),
        ]

    @property
    def event_label(self) -> str:
        """Return a human-readable label for the raw event key."""
        labels = {
            "auth.login": "Signed in",
            "auth.login_failed": "Failed sign-in",
            "auth.login_throttled": "Sign-in throttled",
            "auth.logout": "Signed out",
            "auth.password_changed": "Password changed",
            "auth.password_reset_requested": "Password reset requested",
            "auth.password_reset_throttled": "Password reset throttled",
            "auth.session_expired": "Session expired",
            "auth.session_revoked": "Session revoked",
            "auth.sessions_revoked": "All sessions revoked",
            "auth.new_device_notified": "New-device notice sent",
            "auth.account_deleted": "Account deleted",
            "auth.token_created": "API token created",
            "auth.token_revoked": "API token revoked",
            "auth.token_rotated": "API token rotated",
            "auth.bot_credential_created": "Bot credential created",
            "auth.bot_credential_revoked": "Bot credential revoked",
            "auth.totp_enrolled": "Two-factor enabled",
            "auth.totp_disabled": "Two-factor disabled",
            "auth.totp_recovery_regenerated": "Recovery codes regenerated",
        }
        return labels.get(self.event, self.event.replace("_", " ").replace(".", " · "))

    def __str__(self) -> str:
        """Return the event name and the attempted or affected username."""
        return f"{self.event} — {self.username or 'unknown'}"
