"""Tests for the persistent background job queue (ADR 0060)."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from typing import Any

import pytest
from django.core.management import call_command
from django.db import connection
from django.utils import timezone

from apps.core.exceptions import EditConflict
from apps.core.models.job import Job, JobStatus
from apps.core.models.outbox import OutboxEvent
from apps.core.services.jobs import (
    BACKOFF_BASE_SECONDS,
    claim_jobs,
    complete_job,
    enqueue,
    fail_job,
    get_job_handler,
    ping_job,
    register_job_handler,
    registered_job_handlers,
    run_job,
    run_pending_jobs,
    unregister_job_handler,
)
from apps.core.services.pages import create_page, edit_page
from apps.search.jobs import SEARCH_REINDEX_JOB

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolate_job_handlers():
    """Restore the process-wide handler registry after every test in this module."""
    before = {name: get_job_handler(name) for name in registered_job_handlers()}
    yield
    for name in set(registered_job_handlers()) - set(before):
        unregister_job_handler(name)
    for name, handler in before.items():
        if handler is not None:
            register_job_handler(name, handler)


def test_enqueue_persists_canonical_json_payload():
    """A payload is validated and stored as sorted, compact JSON."""
    job = enqueue("ping", {"b": 2, "a": 1})

    assert job.status == JobStatus.PENDING
    assert job.attempts == 0
    assert job.max_attempts == 5
    assert job.payload == '{"a":1,"b":2}'
    assert job.last_error == ""


@pytest.mark.parametrize(
    ("job_type", "payload", "max_attempts"),
    [
        ("", {}, 5),
        ("   ", {}, 5),
        ("x" * 65, {}, 5),
        ("ping", {"bad": object()}, 5),
        ("ping", ["not", "a", "mapping"], 5),
        ("ping", {}, 0),
    ],
)
def test_enqueue_rejects_invalid_input(job_type, payload, max_attempts):
    """Invalid types, payloads and retry limits create no row."""
    with pytest.raises(ValueError):
        enqueue(job_type, payload, max_attempts=max_attempts)

    assert Job.objects.count() == 0


def test_claim_complete_and_terminal_states():
    """A claimed job is running, cannot be claimed twice, and completes once."""
    job = enqueue("ping", {"key": "value"})

    claimed = claim_jobs(10)

    assert [row.pk for row in claimed] == [job.pk]
    assert claimed[0].status == JobStatus.RUNNING
    assert claimed[0].attempts == 1
    assert claimed[0].started_at is not None
    assert claim_jobs(10) == []

    completed = complete_job(claimed[0])

    assert completed.status == JobStatus.DONE
    assert completed.finished_at is not None
    assert complete_job(completed).status == JobStatus.DONE


def test_claim_respects_run_after_and_limit():
    """Only due rows are claimed, oldest first, up to the requested limit."""
    now = timezone.now()
    first = enqueue("ping", {"n": 1}, run_after=now - timedelta(seconds=2))
    enqueue("ping", {"n": 2}, run_after=now - timedelta(seconds=1))
    enqueue("ping", {"n": 3}, run_after=now + timedelta(minutes=45))

    claimed = claim_jobs(1, now=now)

    assert [row.pk for row in claimed] == [first.pk]
    later = claim_jobs(10, now=now + timedelta(hours=1) - timedelta(seconds=1))
    assert [json.loads(row.payload)["n"] for row in later] == [2, 3]


def test_failure_retries_with_exponential_backoff_then_fails():
    """Each failure doubles the delay until ``max_attempts`` is reached."""
    calls: list[dict[str, Any]] = []

    def boom(payload: dict[str, Any]) -> None:
        calls.append(payload)
        raise RuntimeError("handler down")

    register_job_handler("test.boom", boom)
    enqueue("test.boom", {"n": 1}, max_attempts=3)

    first = run_job(claim_jobs(1)[0])
    assert first.status == JobStatus.PENDING
    assert first.attempts == 1
    assert first.last_error == "RuntimeError: handler down"
    first_delay = (first.run_after - timezone.now()).total_seconds()
    assert BACKOFF_BASE_SECONDS - 5 <= first_delay <= BACKOFF_BASE_SECONDS + 5

    second = run_job(claim_jobs(1, now=first.run_after)[0])
    assert second.status == JobStatus.PENDING
    assert second.attempts == 2
    second_delay = (second.run_after - timezone.now()).total_seconds()
    assert BACKOFF_BASE_SECONDS * 2 - 5 <= second_delay <= BACKOFF_BASE_SECONDS * 2 + 5

    third = run_job(claim_jobs(1, now=second.run_after)[0])
    assert third.status == JobStatus.FAILED
    assert third.attempts == 3
    assert third.finished_at is not None
    assert claim_jobs(1, now=timezone.now() + timedelta(days=1)) == []
    assert len(calls) == 3


def test_unknown_type_and_invalid_payload_fail_the_job():
    """Unregistered types and corrupt payload text are job failures, not crashes."""
    unknown = enqueue("test.missing", {}, max_attempts=1)
    result = run_job(claim_jobs(1)[0])
    assert result.pk == unknown.pk
    assert result.status == JobStatus.FAILED
    assert "Unknown job type" in result.last_error

    broken = enqueue("ping", {}, max_attempts=1)
    Job.objects.filter(pk=broken.pk).update(payload="{not json")
    result = run_job(claim_jobs(1)[0])
    assert result.status == JobStatus.FAILED
    assert "JSONDecodeError" in result.last_error

    not_object = enqueue("ping", {}, max_attempts=1)
    Job.objects.filter(pk=not_object.pk).update(payload="[1, 2]")
    result = run_job(claim_jobs(1)[0])
    assert result.status == JobStatus.FAILED
    assert "not a JSON object" in result.last_error


def test_one_failing_handler_does_not_stop_the_pass():
    """The maintenance pass isolates a failure from other jobs."""
    seen: list[str] = []

    def boom(payload: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    def ok(payload: dict[str, Any]) -> None:
        seen.append(str(payload["name"]))

    register_job_handler("test.boom", boom)
    register_job_handler("test.ok", ok)
    enqueue("test.boom", {}, max_attempts=1)
    enqueue("test.ok", {"name": "second"})

    counts = run_pending_jobs(10)

    assert counts == {"processed": 2, "failed": 1, "retried": 0}
    assert seen == ["second"]
    assert Job.objects.filter(status=JobStatus.FAILED).count() == 1
    assert Job.objects.filter(status=JobStatus.DONE).count() == 1


def test_claim_never_returns_an_already_claimed_row():
    """A second claim skips the row the first worker already took (SQLite path)."""
    first = enqueue("ping", {"n": 1})
    second = enqueue("ping", {"n": 2})

    assert [job.pk for job in claim_jobs(1)] == [first.pk]
    assert [job.pk for job in claim_jobs(5)] == [second.pk]


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(
    connection.vendor == "sqlite",
    reason=(
        "The SQLite test database uses shared-cache table locks, so concurrent "
        "writers raise SQLITE_LOCKED instead of exercising the conditional claim. "
        "Real row locking is verified by the PostgreSQL CI job; SQLite's conditional "
        "fallback is covered by test_claim_never_returns_an_already_claimed_row."
    ),
)
def test_concurrent_claims_never_return_the_same_row():
    """Two PostgreSQL workers claiming at once partition rows without duplicates."""
    expected = 12
    for index in range(expected):
        enqueue("ping", {"n": index})

    barrier = threading.Barrier(3)

    def worker() -> list[int]:
        """Claim one batch after the barrier releases all threads together."""
        try:
            barrier.wait(timeout=10)
            return [job.pk for job in claim_jobs(5)]
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=3) as pool:
        batches = list(pool.map(lambda _: worker(), range(3)))

    claimed = [pk for batch in batches for pk in batch]
    assert len(claimed) == len(set(claimed))
    assert 1 <= len(claimed) <= expected
    assert Job.objects.filter(status=JobStatus.RUNNING).count() == len(claimed)


def test_run_jobs_command_is_idempotent_and_reports_counts():
    """The command drains one pass and a rerun processes zero rows."""
    register_job_handler("test.ok", lambda payload: None)
    enqueue("test.ok", {})
    enqueue("test.ok", {})

    first = StringIO()
    call_command("run_jobs", limit=10, stdout=first)
    assert "processed=2 failed=0 retried=0" in first.getvalue()

    second = StringIO()
    call_command("run_jobs", limit=10, stdout=second)
    assert "processed=0 failed=0 retried=0" in second.getvalue()


def test_run_jobs_once_processes_a_single_job():
    """``--once`` ignores the limit and executes at most one claimed job."""
    enqueue("ping", {})
    enqueue("ping", {})

    output = StringIO()
    call_command("run_jobs", once=True, limit=10, stdout=output)

    assert "processed=1" in output.getvalue()
    assert Job.objects.filter(status=JobStatus.PENDING).count() == 1


def test_run_jobs_command_reports_terminal_failures():
    """A terminally failed job appears in the command's failed count."""

    def boom(payload: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    register_job_handler("test.boom", boom)
    enqueue("test.boom", {}, max_attempts=1)

    output = StringIO()
    call_command("run_jobs", stdout=output)

    assert "processed=1 failed=1" in output.getvalue()


def test_page_writes_enqueue_exactly_one_reindex_job(user):
    """Create and edit each add one job and one revision.created event."""
    created = create_page(title="Jobs Page", main_content="One", author=user).value

    jobs = Job.objects.filter(type=SEARCH_REINDEX_JOB)
    assert jobs.count() == 1
    payload = json.loads(jobs.get().payload)
    assert payload == {"page_id": created.pk, "revision_id": created.current_revision_id}
    assert OutboxEvent.objects.filter(event_type="revision.created").count() == 1

    current = created.current_revision_id
    assert current is not None
    edit_page(page_id=created.pk, author=user, base_revid=current, main="Two")

    assert jobs.count() == 2
    assert OutboxEvent.objects.filter(event_type="revision.created").count() == 2


def test_rejected_edit_leaves_no_job(user):
    """The enqueue shares the revision transaction, so a stale edit writes neither."""
    page = create_page(title="Jobs Conflict", main_content="One", author=user).value
    current = page.current_revision_id
    assert current is not None
    before = Job.objects.filter(type=SEARCH_REINDEX_JOB).count()

    with pytest.raises(EditConflict):
        edit_page(page_id=page.pk, author=user, base_revid=current + 1000, main="Stale")

    assert Job.objects.filter(type=SEARCH_REINDEX_JOB).count() == before


def test_builtin_ping_handler_is_registered():
    """Core registers the maintenance ping handler at startup."""
    assert get_job_handler("ping") is ping_job


def test_expired_claim_retries_and_fences_old_worker():
    queued = enqueue("ping", max_attempts=2)
    now = timezone.now()
    old = claim_jobs(now=now)[0]
    current = claim_jobs(now=now + timedelta(hours=1))[0]
    assert current.pk == queued.pk
    assert current.attempts == 2
    assert fail_job(old, "stale error").status == JobStatus.RUNNING
    assert complete_job(old).status == JobStatus.RUNNING
    assert complete_job(current).status == JobStatus.DONE


def test_expired_last_attempt_fails():
    queued = enqueue("ping", max_attempts=1)
    now = timezone.now()
    claim_jobs(now=now)
    assert claim_jobs(now=now + timedelta(hours=1)) == []
    queued.refresh_from_db()
    assert queued.status == JobStatus.FAILED
    assert queued.last_error == "Worker lease expired"
