"""Transactional outbox events for cross-component delivery (ADR 0014)."""

from __future__ import annotations

import json
import uuid

from django.db import models
from django.utils import timezone


class OutboxEvent(models.Model):
    """One immutable event written in the same transaction as the domain change.

    A relay delivers undelivered rows at least once and marks ``delivered_at``;
    ``event_id`` is the consumer-side idempotency key.
    """

    event_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    event_type = models.CharField(max_length=64, db_index=True)
    event_version = models.PositiveSmallIntegerField(default=1)
    aggregate_type = models.CharField(max_length=32)
    aggregate_id = models.CharField(max_length=64)
    payload = models.TextField()
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True, db_index=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True, db_index=True)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["id"]
        verbose_name = "Outbox event"
        verbose_name_plural = "Outbox events"
        indexes = [
            models.Index(fields=["delivered_at", "id"], name="core_outbox_pending_idx"),
        ]

    def __str__(self) -> str:
        """Return the event type and id."""
        return f"{self.event_type} {self.event_id}"

    def envelope(self) -> dict[str, object]:
        """Return the versioned delivery envelope for this event.

        The shape is fixed by ``docs/contracts/events-v1.md``: the transport is an
        operational choice, the envelope is not.
        """
        return {
            "id": str(self.event_id),
            "type": self.event_type,
            "version": self.event_version,
            "occurred_at": self.occurred_at.isoformat(),
            "aggregate": {"type": self.aggregate_type, "id": self.aggregate_id},
            "data": json.loads(self.payload),
        }
