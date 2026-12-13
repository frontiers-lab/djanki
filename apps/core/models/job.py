"""Persistent background jobs (ADR 0060).

A row records one unit of deferred work. Writers enqueue inside their existing
``transaction.atomic()`` block, so a rejected write leaves no job behind. A worker
claims due rows, runs the registered handler outside the claim transaction and then
records completion or schedules a retry. The transactional outbox remains the
at-least-once event delivery mechanism; this queue is for work that is triggered by
an event but executed later and independently.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class JobStatus(models.TextChoices):
    """Lifecycle states of a background job."""

    PENDING = "pending", "Pending"
    RUNNING = "running", "Running"
    DONE = "done", "Done"
    FAILED = "failed", "Failed"


class Job(models.Model):
    """One deferred unit of work with retry bookkeeping.

    ``payload`` is canonical JSON text rather than a ``JSONField`` so payloads
    serialize identically on SQLite and PostgreSQL and remain easy to inspect.
    ``run_after`` doubles as the backoff clock: a failed job is returned to
    ``pending`` with a later ``run_after`` until ``attempts`` reaches
    ``max_attempts``, at which point it becomes terminally ``failed``.
    """

    type = models.CharField(max_length=64, db_index=True)
    payload = models.TextField(default="{}")
    status = models.CharField(
        max_length=16,
        choices=JobStatus.choices,
        default=JobStatus.PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    max_attempts = models.PositiveIntegerField(default=5)
    run_after = models.DateTimeField(default=timezone.now, db_index=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Job"
        verbose_name_plural = "Jobs"
        indexes = [
            # Claiming scans pending rows that are due, oldest first.
            models.Index(fields=["status", "run_after", "id"], name="core_job_claim_idx"),
            # Operational reporting by type and state.
            models.Index(fields=["type", "status"], name="core_job_type_status_idx"),
        ]

    def __str__(self) -> str:
        """Return the job type, id and current status."""
        return f"{self.type} #{self.pk} ({self.status})"
