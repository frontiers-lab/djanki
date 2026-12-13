"""Deduplication records for watchlist change notifications."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class WatchlistNotice(models.Model):
    """One sent notification for ``(user, revision)``.

    The sweep reads ``revision.created`` outbox events without consuming them, so
    the event stays available to other consumers. This row is the consumer-side
    idempotency key: a repeated sweep sees the notice and does not send again, and
    the unique constraint makes two concurrent sweeps cooperate. A row is written in
    the same transaction as the delivery, so a failed send leaves no row and a later
    run retries it.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="watchlist_notices",
        verbose_name="User",
    )
    revision = models.ForeignKey(
        "core.Revision",
        on_delete=models.CASCADE,
        related_name="watchlist_notices",
        verbose_name="Revision",
    )
    page = models.ForeignKey(
        "core.Page",
        on_delete=models.CASCADE,
        related_name="watchlist_notices",
        verbose_name="Page",
    )
    sent_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Watchlist notice"
        verbose_name_plural = "Watchlist notices"
        ordering = ["-sent_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "revision"],
                name="uniq_watchlist_notice_user_revision",
            ),
        ]
        indexes = [
            models.Index(fields=["revision"], name="idx_watchlist_notice_revision"),
            models.Index(fields=["user", "-sent_at"], name="idx_watchlist_notice_user"),
        ]

    def __str__(self) -> str:
        """Return the user and revision ids."""
        return f"user {self.user_id} notified for revision {self.revision_id}"
