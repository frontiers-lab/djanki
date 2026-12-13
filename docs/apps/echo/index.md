# Echo App

`apps.echo` is the in-app notification centre and the Thanks action. It stores
private per-account notifications and delivery preferences, projects existing
domain events into rows, and exposes a small browser and REST surface. It owns no
page content and never rewrites domain state.

See [ADR 0065](../../arch/decisions/0065-notifications-and-thanks.md).

## Models

- `Notification` — one row per recipient. Fields: `recipient`, `notification_type`,
  `title`, `body`, optional `target_page`/`target_page_title`/`target_revision`,
  optional `actor`/`actor_name`, `read_at`, `created_at`, `dedupe_key` and an
  `extra` JSON object. Indexes cover `(recipient, read_at)` and
  `(recipient, -created_at)`. A conditional unique constraint on
  `(recipient, dedupe_key)` makes fan-out idempotent when the key is set.
- `NotificationPreference` — one lazily created row per account with the
  `in_app` switch. A missing row means enabled, so existing accounts need no data
  migration.
- `Thanks` — one row per `(revision, actor)` with a unique constraint. It is the
  idempotency key for the action.

Notification types: `watch` (a watched page changed), `thanks` (a revision was
thanked), `patrol` (a revision was patrolled), `rollback` (the target's edits were
rolled back) and `block` (the target account was blocked).

## Creation boundaries

Handlers are registered on the typed hook registry from `EchoConfig.ready()`:

| Hook | Handler | Result |
| --- | --- | --- |
| `revision.after_create` | `on_revision_created` | one `watch` row per eligible watcher |
| `page.patrolled` | `on_patrol` | one `patrol` row for the revision author |
| `block.create` | `on_block` | one `block` row for the target account |
| `rollback.perform` | `on_rollback` | one `rollback` row for the target editor |

Every handler uses a savepoint and logs failures instead of raising, so a
notification problem cannot roll back an edit, block or rollback. Watch fan-out
excludes the actor, inactive/soft-deleted accounts, watchers who disabled in-app
delivery, and anyone already notified for that revision. Deleted or suppressed
pages and revisions produce nothing. The fan-out is capped at
`WATCH_NOTIFICATION_LIMIT` (200) watchers and uses one bulk insert.

In-app delivery is independent of the email watchlist sweep (ADR 0036): the
outbox is untouched and a watcher may receive both an email and an in-app row
when both options are on.

## Thanks

`apps.echo.services.thanks.give_thanks(revision_id=..., actor=...)` requires a
signed-in, active account that can read the revision. It rejects self-thanks,
anonymous revisions, deleted or suppressed targets and a second thanks by the
same actor. The `Thanks` row, the author's `thanks` notification and an
`revision.thanked` `OperationLog` row commit together. No new permission is
seeded; authenticated read access is the gate.

Surfaces:

- `POST /thanks/{revision_id}` — browser form action, redirects back with a flash.
- `POST /api/v1/revisions/{lookup}/thanks` — REST, returns the recorded thanks
  (`201`) and the usual error envelope (`400` self/duplicate/anonymous, `409`
  duplicate race, `404` missing or hidden revision).
- `action=thank` on `/api.php` — MediaWiki compatibility, accepts `rev` or
  `revid` and returns `{"thank": {"result": "success", ...}}`.

The revision, history and recent-changes views render a thank button for signed-in
readers when the revision has a different account author and is visible. A
previously thanked revision shows a read-only `thanked` chip.

## Notification centre

- `/notifications/` lists the caller's rows newest first, 50 per page.
  `?unread=1` filters to unread rows. POST actions `mark_read` and
  `mark_all_read` are scoped to the recipient, so a guessed id cannot change
  another account's row.
- Every server-rendered page gets `unread_notification_count` from
  `apps.echo.context_processors.notification_count`. `base.html` renders the
  header bell with a count badge and links to the centre.
- `/preferences/?section=notifications` edits `NotificationPreference.in_app`.

## Interfaces

- Consumes: `apps.core.hooks.register_hook`, `apps.core.selectors`,
  `apps.core.services.revisions.resolve_revision`, the watchlist query helpers
  and `common.utils`.
- Emits: `revision.thanked` through the shared `operation` hook.
- Templates live under `apps/echo/templates/echo/`; `apps/echo/static/echo/echo.css`
  styles the bell badge and list.
- Test coverage: `apps/echo/tests/`.

## Non-goals

- Mentions, echo emails beyond the existing watchlist sweep, digest batching and
  cross-wiki delivery are not implemented.
- The centre is a read/read-state projection; notifications are not a second
  source of truth for revisions, blocks or rollbacks.
