"""Private CheckUser event rows for privacy-sensitive investigations (ADR 0063)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class CheckUserEvent(models.Model):
    """One attributed action recorded for CheckUser lookups.

    Rows are append-only: the recorder only inserts, and the retention command is
    the only supported deletion path. The ``hidden`` flag is a moderation marker;
    lookups omit hidden rows for callers that are not superusers so the events
    never leak through a shared IP or user-agent aggregate.

    ``actor`` may be null after the account is deleted, so ``username`` is a
    snapshot taken at write time. IP addresses and user agents are personal data:
    keep the retention window short and log every lookup (``checkuser.lookup``).
    """

    timestamp = models.DateTimeField(_("Timestamp"), default=timezone.now, db_index=True)
    event = models.CharField(_("Event"), max_length=64, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="checkuser_events",
        verbose_name=_("Actor"),
    )
    username = models.CharField(_("Username"), max_length=150, blank=True, default="")
    ip_address = models.GenericIPAddressField(_("IP address"), null=True, blank=True)
    user_agent = models.CharField(_("User agent"), max_length=512, blank=True, default="")
    target_type = models.CharField(_("Target type"), max_length=32, blank=True, default="")
    target_id = models.PositiveBigIntegerField(_("Target ID"), null=True, blank=True)
    target_title = models.CharField(_("Target title"), max_length=255, blank=True, default="")
    request_id = models.CharField(_("Request ID"), max_length=64, blank=True, default="")
    extra = models.JSONField(_("Extra"), default=dict, blank=True)
    hidden = models.BooleanField(_("Hidden"), default=False, db_index=True)

    class Meta:
        verbose_name = _("CheckUser event")
        verbose_name_plural = _("CheckUser events")
        ordering = ["-timestamp", "-pk"]
        indexes = [
            models.Index(fields=["actor", "-timestamp"], name="idx_cu_actor_time"),
            models.Index(fields=["ip_address", "-timestamp"], name="idx_cu_ip_time"),
            models.Index(fields=["user_agent", "-timestamp"], name="idx_cu_ua_time"),
            models.Index(fields=["event", "-timestamp"], name="idx_cu_event_time"),
        ]

    def __str__(self) -> str:
        """Return the event name and the recorded username snapshot."""
        return f"{self.event} — {self.username or 'unknown'}"
