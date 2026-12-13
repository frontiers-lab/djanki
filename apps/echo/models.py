"""Echo-style per-user notifications, thanks and delivery preferences."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class NotificationType(models.TextChoices):
    """Stable notification kinds rendered by the notification centre."""

    WATCH = "watch", "Watched page changed"
    THANKS = "thanks", "Revision thanked"
    PATROL = "patrol", "Revision patrolled"
    ROLLBACK = "rollback", "Edits rolled back"
    BLOCK = "block", "Account blocked"


class Notification(models.Model):
    """One private in-app notification addressed to one account.

    A notification is a projection of a domain event, never the event itself.
    ``recipient`` owns the row: listing and read-state writes always filter on it
    and no other account can read or mutate it. ``target_page`` and
    ``target_revision`` are nullable because some events (a block) have no page.
    ``dedupe_key`` is the consumer-side idempotency key; it is blank for events
    that may legitimately repeat, and unique per recipient when set.
    """

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        verbose_name="Recipient",
    )
    notification_type = models.CharField(
        max_length=32,
        choices=NotificationType.choices,
        db_index=True,
        verbose_name="Type",
    )
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True, default="")
    target_page = models.ForeignKey(
        "core.Page",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
        verbose_name="Target page",
    )
    target_page_title = models.CharField(max_length=255, blank=True, default="")
    target_revision = models.ForeignKey(
        "core.Revision",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
        verbose_name="Target revision",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sent_notifications",
        verbose_name="Actor",
    )
    actor_name = models.CharField(max_length=150, blank=True, default="")
    dedupe_key = models.CharField(max_length=100, blank=True, default="")
    read_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    extra = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "Notification"
        verbose_name_plural = "Notifications"
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(
                fields=["recipient", "read_at"],
                name="idx_echo_recipient_read",
            ),
            models.Index(
                fields=["recipient", "-created_at"],
                name="idx_echo_recipient_created",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["recipient", "dedupe_key"],
                condition=~models.Q(dedupe_key=""),
                name="uniq_echo_notification_dedupe",
            ),
        ]

    def __str__(self) -> str:
        """Return the notification kind and recipient id."""
        return f"{self.notification_type} for user {self.recipient_id}"

    @property
    def is_unread(self) -> bool:
        """Return whether the notification has not been read yet."""
        return self.read_at is None

    def mark_read(self) -> None:
        """Stamp the read time once; repeated calls are no-ops."""
        if self.read_at is not None:
            return
        self.read_at = timezone.now()
        self.save(update_fields=["read_at"])


class NotificationPreference(models.Model):
    """Per-account switch for in-app notifications.

    The row is created lazily. A missing row means in-app delivery is enabled, so
    existing accounts get notifications without a data migration.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="echo_preferences",
    )
    in_app = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Notification preference"
        verbose_name_plural = "Notification preferences"

    def __str__(self) -> str:
        """Return the owner and the switch value."""
        return f"Notification preferences for {self.user.get_username()}"


class Thanks(models.Model):
    """One actor's thanks for one revision.

    The unique ``(revision, actor)`` constraint is the idempotency key: thanking
    the same revision twice is rejected before a second notification is written.
    """

    revision = models.ForeignKey(
        "core.Revision",
        on_delete=models.CASCADE,
        related_name="thanks",
        verbose_name="Revision",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="given_thanks",
        verbose_name="Actor",
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "Thanks"
        verbose_name_plural = "Thanks"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "actor"],
                name="uniq_echo_thanks_revision_actor",
            ),
        ]
        indexes = [
            models.Index(
                fields=["revision", "-created_at"],
                name="idx_echo_thanks_revision",
            ),
            models.Index(
                fields=["actor", "-created_at"],
                name="idx_echo_thanks_actor",
            ),
        ]

    def __str__(self) -> str:
        """Return the revision and actor ids."""
        return f"thanks for revision {self.revision_id} by user {self.actor_id}"
