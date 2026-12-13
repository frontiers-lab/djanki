"""Per-user page watchlist entries."""

from django.conf import settings
from django.db import models
from django.utils import timezone


class Watch(models.Model):
    """One user's watch of one page."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="watches",
    )
    page = models.ForeignKey(
        "core.Page",
        on_delete=models.CASCADE,
        related_name="watches",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this watch stops counting; null means it never expires.",
    )

    @property
    def is_active(self) -> bool:
        """Return whether this watch has not expired."""
        return self.expires_at is None or self.expires_at > timezone.now()

    class Meta:
        verbose_name = "Watch"
        verbose_name_plural = "Watches"
        constraints = [
            models.UniqueConstraint(fields=["user", "page"], name="uniq_user_page_watch"),
        ]
        indexes = [
            models.Index(fields=["user", "-created_at"], name="idx_user_watch_time"),
        ]

    def __str__(self) -> str:
        """Return the user and page ids."""
        return f"user {self.user_id} watches page {self.page_id}"
