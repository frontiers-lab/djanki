# 0065 — In-app notifications and Thanks

- Status: Accepted
- Date: 2026-12-14

## Context

Djanki already writes `revision.created` to the outbox, emails opted-in watchers
from a cron sweep (ADR 0036), records moderation actions in `OperationLog`, and
serves a watchlist in the browser. There was no private, immediate in-app surface
for "someone touched something of yours", and no way to thank an editor.
MediaWiki's Echo extension supplies both: a per-user notification list with a
header badge, and `action=thank` with one thanks per actor and revision.

The write paths that should produce notifications already publish typed hooks:
`revision.after_create`, `page.patrolled`, `block.create` and `rollback.perform`.
Using those boundaries keeps `apps.core` and `apps.user` free of a dependency on
the notification app.

## Decision

1. **A separate app.** `apps.echo` owns `Notification`, `NotificationPreference`
   and `Thanks`. It is added to `INSTALLED_APPS` and ships one initial migration.
   It does not add fields to `UserPreferences`, so the migration can stay in the
   new app and one migration creates the whole surface.
2. **Private projection rows.** A notification belongs to one recipient and is
   read, listed and marked read only through recipient-scoped queries. It stores a
   snapshot of the page title and actor name so the row remains readable after a
   rename, while `target_page` and `target_revision` provide links. The target
   pair is nullable because a block has no page.
3. **Dedupe key.** `(recipient, dedupe_key)` is unique while the key is non-empty.
   Watch fan-out uses `watch:<revid>`, patrol uses `patrol:<revid>`, rollback uses
   `rollback:<revid>` and thanks uses `thanks:<thanks-id>`. Events that may
   legitimately repeat (a new block) leave the key blank. A concurrent loser of
   the unique constraint returns without writing.
4. **Hook boundaries, not write-path coupling.** `EchoConfig.ready()` registers
   handlers for `revision.after_create`, `page.patrolled`, `block.create` and
   `rollback.perform`. Each handler runs in a savepoint, catches failures and logs
   them, because a notification must never roll back the domain change.
5. **Bounded, visible fan-out.** Watch notification excludes the actor, inactive
   and soft-deleted accounts, disabled preferences, and already-notified rows.
   Deleted or suppressed pages and revisions produce nothing. At most 200
   watchers are notified per revision, using one bulk insert; everyone else keeps
   the watch row and the watchlist/recent-changes views.
6. **One switch, lazily created.** `NotificationPreference.in_app` defaults to
   true, and a missing row means enabled. The preferences page gains a
   Notifications section. Email stays on its existing independent opt-in.
7. **Thanks is an authenticated social action, not a new permission.**
   `give_thanks` requires a signed-in, active account that can read the revision.
   It rejects self-thanks, anonymous revisions, hidden targets and duplicates.
   The unique `(revision, actor)` row, the author's notification and a
   `revision.thanked` operation-log row commit in one transaction.
8. **Three surfaces for thanks.** The browser action is
   `POST /thanks/{revision_id}`; REST is
   `POST /api/v1/revisions/{lookup}/thanks`; MediaWiki compatibility uses
   `action=thank` with `rev` or `revid`. The revision, history and recent-changes
   pages render the button only for permitted, non-self, visible revisions.
9. **No registry changes.** New template strings use Django `{% translate %}` and
   Python messages use `gettext`, because the interface-message registry is
   coordinator-owned. The UI can be localized through normal Django catalogues.

## Consequences

- A watcher sees an in-app row promptly after the edit commits, without waiting
  for a cron sweep, and the outbox remains available to every other consumer.
- A popular page cannot turn an edit into hundreds of inserts; the limit is
  explicit and logged.
- Suppressed and deleted material never leaks through a notification.
- Thanks is idempotent per actor/revision and cannot notify the actor about
  themselves.
- The migration is self-contained in `apps.echo` and does not modify the user
  app's migration leaf.

## Rejected alternatives

- **Fields on `UserPreferences`.** A cross-app `AddField` cannot be expressed in
  an `apps.echo` migration, so it would force a second migration in `apps.user`.
  A dedicated preference row keeps the one-migration rule and belongs with the
  notification feature.
- **Sending notifications from `create_revision`.** Direct calls would couple
  core to echo and extend the write path. The existing hooks already run inside
  the transaction and name the right boundaries.
- **A cron sweep for in-app rows.** The in-app centre should be timely; the email
  sweep's at-least-once delivery and dedupe table exist because it sends external
  mail, which is a different problem.
- **A unique `(revision, actor)` constraint on `Notification`.** A revision's
  author may receive thanks from several actors, so uniqueness belongs to the
  `Thanks` row, not the notification.
- **A new `thank` permission.** Thanks is a lightweight social action; requiring
  read access and an account matches the intended MediaWiki behaviour and avoids
  a seeded group change.

## Follow-up

- Coordinator-owned indexes (`docs/routes/index.md`, `docs/arch/decisions/index.md`,
  `docs/todo.md`, `docs/zh-Hans/**`, `CLAUDE.md`, `locale/**` and the interface
  message registry) are reported for merge rather than edited here.
- Mentions, digests, notification emails and per-type switches are future work.
