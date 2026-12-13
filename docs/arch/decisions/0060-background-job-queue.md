# ADR 0060 — Persistent background job queue

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0014](0014-replaceable-components-and-language-neutrality.md),
  [ADR 0020](0020-typed-hooks-and-plugin-host.md),
  [ADR 0030](0030-typed-hook-completion.md)

## Context

Some work triggered by a wiki write should not run in the request transaction:
pushing a page to an external search service, rendering or warming a cache, sending
a deferred notification, or retrying an operation whose dependency was briefly
unavailable. Running such work synchronously makes an edit wait on a network peer
and turns a peer outage into an edit failure.

Djanki already has two mechanisms, but neither is a job queue:

- **Typed hooks** (`common/hooks.py`) run synchronously inside the write
  transaction. They are the right boundary for validation, vetoes and
  transaction-consistent observers, but they cannot defer work or retry it.
- **The transactional outbox** (`core.OutboxEvent`, ADR 0014) records domain events
  in the write transaction and a relay delivers them to sinks at least once. It is
  an event fan-out contract, not a work scheduler: consumers must deduplicate by
  event id, and a redelivery is expected rather than a retry of one unit of work.

Using the outbox as a queue would mean enqueueing work from an at-least-once sink,
which duplicates jobs unless every consumer implements its own idempotency. Code
needing a retry policy would also have to invent attempts, backoff and terminal
failure state.

## Decision

Add a persistent job queue to `apps.core`, implemented by `core.Job` and
`apps/core/services/jobs.py`.

### Model

`Job` stores `type` (handler name, at most 64 characters), `payload` (canonical
JSON text), `status` (`pending`, `running`, `done`, `failed`), `attempts`,
`max_attempts`, `run_after`, `last_error`, `created_at`, `updated_at`,
`started_at` and `finished_at`. A composite `(status, run_after, id)` index serves
claiming and a `(type, status)` index serves operational reporting. The payload is
text rather than a database JSON field so it serializes identically on SQLite and
PostgreSQL, matching the existing canonical-content rule.

### Lifecycle

1. `enqueue(type, payload, run_after=None, max_attempts=5)` validates the type and
   payload and inserts the row inside `transaction.atomic()`. Called from a write
   service, it is a savepoint in the caller's transaction: a rejected edit writes
   no job, and a committed edit always has exactly one.
2. `claim_jobs(limit)` selects pending rows whose `run_after` is due, oldest
   first. On PostgreSQL and other row-locking backends it uses
   `select_for_update(skip_locked=True)`; concurrent workers skip locked rows.
   SQLite ignores `SELECT ... FOR UPDATE`, so it uses a lock-free candidate read
   followed by a conditional `pending -> running` update. The claim transaction
   commits before any handler runs.
3. `run_job(job)` decodes the payload and calls the registered handler. The handler
   runs outside a database transaction so it may perform network or file work.
4. `complete_job` marks the row `done`. `fail_job` records the error and either
   returns the job to `pending` with an exponential `run_after`
   (`min(3600, 30 * 2 ** (attempts - 1))` seconds) or, once `attempts` reaches
   `max_attempts`, marks it terminally `failed`. Completion and failure updates are
   conditional on `running`, so a duplicate outcome is a no-op.

`attempts` is incremented at claim time, which means a crashed worker has already
recorded its attempt; a row left `running` is a known operational gap (see
Follow-up). An unknown type, corrupt payload JSON and any handler exception are job
failures rather than worker crashes, and one failure never stops the rest of a
pass.

### Handler registration

Handlers are process-local and registered from `AppConfig.ready()` through
`register_job_handler`. Core registers `ping`, a no-op used for tests and smoke
checks. `apps.search` registers `search.reindex`, which calls
`push_page()` and returns immediately when `DJANKI_SEARCH_SERVICE_URL` is unset.

### Search integration

Search enqueues its reindex job from the synchronous `revision.after_create` hook,
which `create_revision()` emits exactly once alongside `record_event()` for
`revision.created`. It deliberately does **not** consume outbox rows: the outbox
relay is at-least-once, so a redelivery there would enqueue a duplicate job. The
job payload carries `page_id` and `revision_id`; the handler pushes the page's
then-current state and is idempotent if two jobs for consecutive revisions race.

### Operator surface

`manage.py run_jobs [--limit N] [--once]` claims and executes one bounded pass
(default 100 jobs; `--once` runs a single job) and prints
`processed=… failed=… retried=…`. It is safe to rerun and makes no claim about
exactly-once execution.

## Consequences

- Deferred work has durable state, bounded retries and an inspection surface
  (`status`, `attempts`, `last_error`) without a broker or new dependency.
- The write path gains one insert per enqueued job. For a page revision this is one
  row; hooks remain synchronous, so editors still pay for any hook work.
- PostgreSQL gets real concurrent claiming. SQLite is correct for a single worker
  and best-effort for several; the PostgreSQL CI job is the concurrency test.
- Handlers are trusted in-process code, like plugins. Payloads are data, not code.
- The queue does not replace the outbox or the hook registry. Events still fan out
  through the outbox, synchronous invariants still live in hooks, and deferred work
  lives in jobs.

## Rejected alternatives

- **Use the outbox as the queue.** Delivery is at-least-once by contract, so every
  consumer would need its own deduplication and retry state. The outbox also has no
  attempt cap or backoff clock.
- **Run everything in hooks.** A slow or unavailable peer would block or fail the
  edit, and there is no retry.
- **Add Celery/RQ/Redis.** The project has no broker dependency and no operational
  need for one at this scale; a database queue keeps deployment unchanged and the
  transaction boundary explicit.
- **A `JSONField` payload.** It would behave differently across backends and break
  the canonical-text convention used by content and events.

## Follow-up

- Add a lease or `started_at`-based reaper so jobs abandoned by a crashed worker
  return to `pending` instead of staying `running`.
- Consider `enqueue` deduplication keys for producers that can legitimately enqueue
  the same logical work twice.
- Move more periodic maintenance (watchlist notices, protection expiry) onto job
  types once the queue has production mileage.
