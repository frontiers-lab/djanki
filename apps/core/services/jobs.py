"""Persistent background job queue (ADR 0060).

This module is the only write path for :class:`~apps.core.models.job.Job`. It
complements, rather than replaces, the transactional outbox: the outbox delivers
events to sinks at least once, while a job queue records *work* and lets a worker
execute it later with retries.

Queue semantics:

* **Enqueue is transactional.** ``enqueue`` writes inside the caller's
  ``transaction.atomic()`` block. A rolled-back edit leaves no job.
* **Claim is exclusive where the database supports it.** ``claim_jobs`` selects
  pending, due rows with ``select_for_update(skip_locked=True)`` under PostgreSQL
  and other row-locking backends. SQLite ignores ``SELECT ... FOR UPDATE``, so the
  claim falls back to a conditional status update; concurrent SQLite workers are
  best-effort and the PostgreSQL CI job verifies real row locking.
* **Execution is outside the claim transaction.** A handler may perform network or
  file work. Completion and failure are recorded in their own short transactions.
* **Retries use exponential backoff.** ``attempts`` is incremented when a row is
  claimed. A failure returns the job to ``pending`` with ``run_after`` moved
  forward by ``BACKOFF_BASE_SECONDS * 2 ** (attempts - 1)`` capped at
  ``BACKOFF_MAX_SECONDS``; once ``attempts >= max_attempts`` it becomes terminal
  ``failed``.
* **Handlers are process-local.** Feature apps register them at startup through
  :func:`register_job_handler`. An unknown type is a job failure, not an enqueue
  error, so a producer does not need the consumer to be importable.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from django.db import connection, transaction
from django.db.models import F, QuerySet
from django.utils import timezone

from apps.core.models.job import Job, JobStatus

logger = logging.getLogger(__name__)

JobHandler = Callable[[dict[str, Any]], None]
"""A callable that executes one job payload and raises to request a retry."""

PING_JOB = "ping"
"""Built-in no-op job type used for tests and operational smoke checks."""

DEFAULT_MAX_ATTEMPTS = 5
"""Default number of claims before a job is terminally failed."""

BACKOFF_BASE_SECONDS = 30
"""Delay before the first retry; doubles for each later attempt."""

BACKOFF_MAX_SECONDS = 3600
"""Upper bound on the exponential retry delay."""

MAX_JOB_TYPE_LENGTH = 64
"""Maximum stored job type length, matching the model field."""

_HANDLERS: dict[str, JobHandler] = {}
_HANDLERS_LOCK = threading.RLock()


def _serialize_payload(payload: Mapping[str, Any]) -> str:
    """Return canonical JSON text for a job payload.

    Raises:
        ValueError: If ``payload`` is not a mapping or contains values that cannot
            be represented as JSON.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("Job payload must be a mapping")
    try:
        return json.dumps(
            dict(payload),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Job payload must be JSON-serializable") from exc


def _validate_job_type(job_type: str) -> str:
    """Return the stripped job type or raise ``ValueError`` when invalid."""
    if not isinstance(job_type, str):
        raise ValueError("Job type must be a string")
    normalized = job_type.strip()
    if not normalized:
        raise ValueError("Job type must not be empty")
    if len(normalized) > MAX_JOB_TYPE_LENGTH:
        raise ValueError(f"Job type must be at most {MAX_JOB_TYPE_LENGTH} characters")
    return normalized


def register_job_handler(job_type: str, handler: JobHandler) -> None:
    """Register or replace the handler for one job type.

    Registration is process-local and idempotent: ``AppConfig.ready()`` may run
    more than once under test settings, and the last registration wins.

    Raises:
        ValueError: If the job type is invalid or ``handler`` is not callable.
    """
    normalized = _validate_job_type(job_type)
    if not callable(handler):
        raise ValueError("Job handler must be callable")
    with _HANDLERS_LOCK:
        _HANDLERS[normalized] = handler


def unregister_job_handler(job_type: str) -> bool:
    """Remove a handler, returning whether one was registered."""
    with _HANDLERS_LOCK:
        return _HANDLERS.pop(job_type, None) is not None


def get_job_handler(job_type: str) -> JobHandler | None:
    """Return the handler for ``job_type``, or ``None`` when none is registered."""
    with _HANDLERS_LOCK:
        return _HANDLERS.get(job_type)


def registered_job_handlers() -> tuple[str, ...]:
    """Return the registered job type names, sorted (diagnostics and tests)."""
    with _HANDLERS_LOCK:
        return tuple(sorted(_HANDLERS))


def ping_job(payload: dict[str, Any]) -> None:
    """Built-in maintenance handler that intentionally does nothing.

    It proves the enqueue/claim/complete pipeline without external side effects and
    is useful for a deployment smoke test.
    """
    logger.debug("ping job payload %s", json.dumps(payload, ensure_ascii=False, sort_keys=True))


def enqueue(
    job_type: str,
    payload: Mapping[str, Any] | None = None,
    *,
    run_after: datetime | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> Job:
    """Persist one job row inside a transaction and return it.

    Call this from inside the caller's ``transaction.atomic()`` block when the job
    must commit or roll back with a domain change. The nested atomic block is a
    savepoint, so a serialization error still rolls the surrounding write back.

    Args:
        job_type: Registered handler name, at most 64 characters.
        payload: JSON-serializable keyword payload; ``None`` means ``{}``.
        run_after: Earliest claim time; ``None`` means immediately.
        max_attempts: Claims allowed before the job is terminally failed.

    Raises:
        ValueError: If the type, payload or retry limit is invalid.
    """
    normalized = _validate_job_type(job_type)
    serialized = _serialize_payload(payload if payload is not None else {})
    if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
        raise ValueError("max_attempts must be a positive integer")
    moment = run_after if run_after is not None else timezone.now()
    with transaction.atomic():
        return Job.objects.create(
            type=normalized,
            payload=serialized,
            run_after=moment,
            max_attempts=max_attempts,
        )


def _due_jobs(moment: datetime) -> QuerySet[Job]:
    """Return the base queryset of pending, due jobs in claim order."""
    return Job.objects.filter(status=JobStatus.PENDING, run_after__lte=moment).order_by(
        "run_after", "id"
    )


def _mark_running(job: Job, moment: datetime) -> bool:
    """Transition one pending job to running atomically, returning whether it won."""
    with transaction.atomic():
        updated = Job.objects.filter(
            pk=job.pk, status=JobStatus.PENDING, run_after__lte=moment
        ).update(
            status=JobStatus.RUNNING,
            attempts=F("attempts") + 1,
            started_at=moment,
            updated_at=moment,
        )
    if updated:
        job.refresh_from_db()
    return bool(updated)


def _claim_with_row_locks(limit: int, moment: datetime) -> list[Job]:
    """Claim due jobs under ``FOR UPDATE SKIP LOCKED`` for locking backends.

    The locks are held until the surrounding transaction commits, so a concurrent
    worker skips these rows instead of blocking or returning them.
    """
    claimed: list[Job] = []
    with transaction.atomic():
        rows = list(_due_jobs(moment).select_for_update(skip_locked=True)[:limit])
        for job in rows:
            if _mark_running(job, moment):
                claimed.append(job)
    return claimed


def _claim_with_conditional_updates(limit: int, moment: datetime) -> list[Job]:
    """Claim due jobs on a backend without row locking, such as SQLite.

    The candidate selection runs in autocommit and holds no lock; each row is then
    won with a conditional ``pending -> running`` update. Only one worker's update
    can match a pending row, so the same job is never returned twice.
    """
    candidate_ids = list(_due_jobs(moment).values_list("pk", flat=True)[:limit])
    claimed: list[Job] = []
    for pk in candidate_ids:
        job = Job.objects.get(pk=pk)
        if _mark_running(job, moment):
            claimed.append(job)
    return claimed


JOB_LEASE = timedelta(hours=1)


def _recover_expired_jobs(moment: datetime) -> None:
    """Release abandoned claims while retaining their consumed attempt."""
    expired = Job.objects.filter(status=JobStatus.RUNNING, started_at__lte=moment - JOB_LEASE)
    expired.filter(attempts__gte=F("max_attempts")).update(
        status=JobStatus.FAILED,
        finished_at=moment,
        last_error="Worker lease expired",
        updated_at=moment,
    )
    expired.filter(attempts__lt=F("max_attempts")).update(
        status=JobStatus.PENDING,
        run_after=moment,
        last_error="Worker lease expired",
        updated_at=moment,
    )


def claim_jobs(limit: int = 1, *, now: datetime | None = None) -> list[Job]:
    """Claim up to ``limit`` pending jobs that are due and mark them running.

    Under PostgreSQL (and other row-locking backends) the select uses
    ``FOR UPDATE SKIP LOCKED`` so concurrent workers never contend for the same
    row. SQLite ignores ``SELECT ... FOR UPDATE``, so it takes a lock-free
    candidate read followed by conditional status updates; the writes are short
    and only one worker wins each row. The claim commits before any handler runs.

    Args:
        limit: Maximum number of jobs to claim; values below one return ``[]``.
        now: Clock override, used by tests and backoff assertions.

    Returns:
        The claimed jobs, oldest due first, with ``attempts`` incremented and
        ``started_at`` set.
    """
    if limit < 1:
        return []
    moment = now if now is not None else timezone.now()
    _recover_expired_jobs(moment)
    return _claim_due_jobs(limit, moment)


def _claim_due_jobs(limit: int, moment: datetime) -> list[Job]:
    if connection.features.has_select_for_update:
        return _claim_with_row_locks(limit, moment)
    return _claim_with_conditional_updates(limit, moment)


def complete_job(job: Job) -> Job:
    """Mark a running job done and return the refreshed row.

    The update is conditional on ``running`` so a duplicate completion (for
    example after a worker crash and manual replay) is a no-op.
    """
    moment = timezone.now()
    with transaction.atomic():
        Job.objects.filter(pk=job.pk, status=JobStatus.RUNNING, attempts=job.attempts).update(
            status=JobStatus.DONE,
            finished_at=moment,
            last_error="",
            updated_at=moment,
        )
    return Job.objects.get(pk=job.pk)


def _backoff_delay(attempts: int) -> timedelta:
    """Return the exponential retry delay for an attempt count.

    ``attempts`` is the number of claims so far, at least one. The doubling stops
    as soon as the cap is reached, so a large ``max_attempts`` cannot build an
    unbounded integer power.
    """
    exponent = max(attempts - 1, 0)
    seconds = BACKOFF_BASE_SECONDS
    for _ in range(exponent):
        if seconds >= BACKOFF_MAX_SECONDS:
            break
        seconds = min(BACKOFF_MAX_SECONDS, seconds * 2)
    return timedelta(seconds=seconds)


def fail_job(job: Job, error: BaseException | str) -> Job:
    """Record a failure and either schedule a retry or fail the job terminally.

    ``attempts`` was incremented by :func:`claim_jobs`. While it is below
    ``max_attempts`` the job returns to ``pending`` with an exponentially delayed
    ``run_after``; otherwise it becomes ``failed`` with ``finished_at`` set. The
    stored error is truncated to fit diagnostics without unbounded growth.
    """
    message = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    message = message[:2000]
    moment = timezone.now()
    with transaction.atomic():
        current = Job.objects.filter(pk=job.pk).values_list("attempts", "max_attempts").first()
        if current is None:
            return Job.objects.get(pk=job.pk)
        attempts, max_attempts = current
        if attempts >= max_attempts:
            status = JobStatus.FAILED
            run_after = job.run_after
            finished_at: datetime | None = moment
        else:
            status = JobStatus.PENDING
            run_after = moment + _backoff_delay(attempts)
            finished_at = None
        Job.objects.filter(pk=job.pk, status=JobStatus.RUNNING, attempts=job.attempts).update(
            status=status,
            run_after=run_after,
            last_error=message,
            finished_at=finished_at,
            updated_at=moment,
        )
    return Job.objects.get(pk=job.pk)


def run_job(job: Job) -> Job:
    """Execute one claimed job and persist its outcome.

    The handler only receives the decoded payload. Payload decoding, an unknown
    job type and any handler exception are all recorded as failures, so one bad
    job cannot escape the worker loop. The handler runs outside the claim
    transaction.
    """
    if job.status != JobStatus.RUNNING:
        raise ValueError(f"Job {job.pk} is {job.status}, not running")
    handler = get_job_handler(job.type)
    if handler is None:
        return fail_job(job, f"Unknown job type: {job.type}")
    try:
        decoded = json.loads(job.payload)
        if not isinstance(decoded, dict):
            raise ValueError("Job payload is not a JSON object")
        handler(decoded)
    except Exception as exc:  # noqa: BLE001 - every handler failure becomes a retry
        logger.exception("background job %s (%s) failed", job.pk, job.type)
        return fail_job(job, exc)
    return complete_job(job)


def run_pending_jobs(limit: int = 100) -> dict[str, int]:
    """Claim and run at most ``limit`` due jobs in one pass.

    A failing job is retried or terminally failed by :func:`run_job` and does not
    stop the rest of the pass.

    Returns:
        Counts with ``processed`` (claimed and executed), ``failed`` (terminal
        failures) and ``retried`` (returned to pending for a later attempt).
    """
    processed = 0
    failed = 0
    retried = 0
    if limit > 0:
        _recover_expired_jobs(timezone.now())
    for _ in range(limit):
        claimed = _claim_due_jobs(1, timezone.now())
        if not claimed:
            break
        result = run_job(claimed[0])
        processed += 1
        if result.status == JobStatus.FAILED:
            failed += 1
        elif result.status == JobStatus.PENDING:
            retried += 1
    return {"processed": processed, "failed": failed, "retried": retried}


__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_MAX_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "JobHandler",
    "MAX_JOB_TYPE_LENGTH",
    "PING_JOB",
    "claim_jobs",
    "complete_job",
    "enqueue",
    "fail_job",
    "get_job_handler",
    "ping_job",
    "register_job_handler",
    "registered_job_handlers",
    "run_job",
    "run_pending_jobs",
    "unregister_job_handler",
]
