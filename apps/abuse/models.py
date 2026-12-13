"""Persistent abuse-filter definitions and their append-only hit log (ADR 0062)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from django.utils import timezone


class AbuseFilter(models.Model):
    """One administrator-defined abuse rule and the actions it applies.

    ``rule`` is the documented expression language from :mod:`apps.abuse.rules`;
    ``actions`` is a comma-separated action list (``warn``, ``block``,
    ``tag:<name>``, ``log``, ``log:hidden``). The definition is deliberately not
    validated in :meth:`save`: every browser and service write goes through
    :mod:`apps.abuse.services.filters`, which compiles and validates the rule
    first, while direct ORM writes stay available for migrations and fixtures.
    """

    name = models.CharField(max_length=255, unique=True, verbose_name="Name")
    description = models.TextField(blank=True, default="")
    enabled = models.BooleanField(default=True, db_index=True)
    rule = models.TextField()
    actions = models.CharField(max_length=255, default="log")
    warning_message = models.TextField(blank=True, default="")
    hit_count = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Abuse filter"
        verbose_name_plural = "Abuse filters"
        ordering = ["name"]
        indexes = [
            models.Index(fields=["enabled", "id"], name="idx_abuse_filter_enabled"),
        ]

    def __str__(self) -> str:
        """Return the filter name."""
        return self.name


class AbuseFilterLog(models.Model):
    """One append-only record of a filter match.

    Rows are never updated or deleted through the model API: the log is an audit
    trail, and a mistakenly hidden or wrong entry is corrected by writing a new
    one. ``filter_name`` and ``matched_rule`` are snapshots so renaming or editing
    a filter does not rewrite history. ``hidden`` rows are visible only to callers
    with ``core.suppress_page`` or superuser status.
    """

    filter = models.ForeignKey(
        AbuseFilter,
        on_delete=models.PROTECT,
        related_name="logs",
        verbose_name="Filter",
    )
    filter_name = models.CharField(max_length=255, blank=True, default="")
    action = models.CharField(max_length=32, default="log")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="abuse_filter_logs",
        verbose_name="User",
    )
    user_name = models.CharField(max_length=150, blank=True, default="")
    page_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    page_title = models.CharField(max_length=255, blank=True, default="")
    matched_rule = models.TextField(blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    hidden = models.BooleanField(default=False, db_index=True)

    class Meta:
        verbose_name = "Abuse filter log"
        verbose_name_plural = "Abuse filter logs"
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["filter", "-created_at"], name="idx_abuse_log_filter"),
            models.Index(fields=["page_id", "-created_at"], name="idx_abuse_log_page"),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Insert a new row, refusing every update of an existing row."""
        if not self._state.adding:
            raise RuntimeError("AbuseFilterLog is append-only; write a new row instead")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        """Refuse deletion; the audit history is append-only."""
        raise RuntimeError("AbuseFilterLog is append-only and cannot be deleted")

    def __str__(self) -> str:
        """Return a short description of the filter and action."""
        return f"{self.filter_name or self.filter_id}: {self.action}"
