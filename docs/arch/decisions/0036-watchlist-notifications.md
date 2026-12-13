# 0036 — Watchlist change notifications

- Status: Accepted
- Date: 2026-12-13
- Spec: `docs/superpowers/plans/2026-12-13-followups.md` (Wave 3, watchlist notifications)

## Context

The watchlist shows recent changes to watched pages in the browser, but nothing
told a watcher by email when a watched page received a new revision. MediaWiki's
"Email me when a watched page changes" option is opt-in and notification-capable.
Djanki already has:

- an immutable `core.OutboxEvent` log where every `create_revision` writes one
  `revision.created` event inside the write transaction (ADR 0014);
- `user.Watch` rows and watch-on-edit/watch-on-create preferences;
- `apps.user.services.email` helpers and the account-email opt-in
  `UserPreferences.email_allow`;
- a cron-style sweep pattern with a dedupe table
  (`ProtectionExpiryNotice` + `notify_protection_expiry`).

Notification must not slow the edit transaction, must survive relay retries
without double-sending, must never leak deleted or suppressed material, and must
leave `OutboxEvent` rows available to every other consumer.

## Decision

1. **Opt-in preference.** `UserPreferences.watchlist_email` is a typed
   `BooleanField` defaulting to `False`. A missing preferences row therefore
   means "off"; the user must explicitly enable it in the watchlist preference
   tab. `update_preferences` accepts the field, and the browser form posts it as
   a checkbox.
2. **Dedupe model.** `user.WatchlistNotice` stores `user`, `revision`, `page` and
   `sent_at`, with a unique `(user, revision)` constraint and indexes on
   `revision` and `(user, -sent_at)`. It is the consumer-side idempotency key;
   the outbox is not consumed.
3. **Cron sweep from the outbox.** `apps.user.services.watchlist_notifications.
   notify_watchlist_changes(limit=None)` reads `revision.created` events oldest
   first and examines at most `limit` events per pass (`None` examines the whole
   log). It parses `revision_id`, `page_id`, `title`, `namespace`, `actor` and
   `comment` from the event payload, loads the revision and page, and finds
   watchers excluding the author (`revision.author_id`). It does not set
   `delivered_at`; the relay and every other consumer keep receiving the event.
4. **Recipient gating.** A watcher receives a message only when they are active,
   not soft-deleted, have an address, have confirmed it, and have both
   `email_allow=True` and `watchlist_email=True`. Missing preference rows are not
   eligible because `watchlist_email` defaults to false. When `email_available()`
   is false every candidate is counted as skipped and no notice is recorded
   (disable/re-enable therefore sends later).
5. **Visibility.** A deleted or suppressed page, or a suppressed (or
   revision-deleted) revision, produces no message at all — not even a "skipped"
   count — so titles, editors and summaries cannot leak through email. The page
   URL also falls back to `Special:PageInfo` when the revision has no title.
6. **Atomic per-watcher dedupe and send.** For each eligible watcher the sweep
   opens `transaction.atomic()`, calls `WatchlistNotice.objects.get_or_create`
   and sends inside that block. A successful send commits the notice; a delivery
   exception rolls the insert back so a later pass can resend. The unique
   constraint makes concurrent sweeps cooperate: the loser observes the existing
   row (or an `IntegrityError`) and skips without sending. This is the only
   transaction that spans an external send; the edit path stays untouched.
7. **Message and links.** `send_watchlist_change_email()` formats one plain-text
   message with the page title, editor, edit summary, minor/bot flags, the
   revision permalink and the page link. Links are built with `reverse()` and
   prefixed with `DJANKI_SITE_URL`, following the protection-expiry helper. It
   sends through `_send_envelope()` with `kind="watchlist_change"`, so the
   `email.send` filter (ADR 0030/E2) can rewrite or veto it like every other
   message. Send failures are raised to the sweep, logged and counted as `failed`.
8. **Command.** `manage.py notify_watchlist [--limit N]` mirrors
   `notify_protection_expiry` and prints `sent=… skipped=… failed=…`.
9. **Migration.** `user.0013_watchlist_notifications` adds the preference field
   and creates `WatchlistNotice`; it depends on `user.0012_block_parity_flags`.
   No core migration is created.

## Consequences

- Watchers opt in once and receive one email per revision per watcher; repeated
  relay passes, retries and cron invocations are idempotent.
- A failed delivery is retried without re-sending to watchers who already
  succeeded, because the dedupe grain is `(user, revision)`.
- The outbox remains the single source of change facts and other consumers are
  unaffected; the sweep is read-only on it.
- The email path is plain text and uses the site default language, matching the
  existing account and protection messages rather than adding per-recipient
  rendering to cron.
- Localized repeated scans are safe but linear in the number of
  `revision.created` events; `--limit` lets an operator bound one pass while
  draining a backlog.

## Rejected alternatives

- **Notifying inside `create_revision`.** Sending mail in the write transaction
  would couple edits to the mail backend, extend lock time and make a backend
  outage roll back content.
- **Marking outbox events delivered.** `delivered_at` belongs to the relay and
  other consumers; a notification consumer that consumed the row would starve
  them. Dedupe rows are the correct consumer-local state.
- **A relay sink that sends email.** Sinks are at-least-once and may be retried
  or replayed; per-watcher dedupe and content visibility would have to move into
  the sink anyway, and the relay would then be tied to a mail backend.
- **Deduping on `(page, user)`.** A watcher may legitimately receive several
  revisions in a run; deduping per page would drop all but one. The revision is
  the meaningful delivery unit.
- **Writing the notice before the send and deleting it on failure.** A process
  crash between send and delete would permanently suppress the message. Rolling
  back the insert with the failed send has no such window.
- **Sending when a watcher has only `email_allow=True`.** `email_allow` governs
  user-to-user email; watchlist notifications are a separate opt-in and default
  to off to avoid surprising mail to existing accounts.

## Follow-up

- Shared index rows (`docs/todo.md`, `docs/routes/index.md`,
  `docs/arch/decisions/index.md`, `docs/zh-Hans/**`, `CLAUDE.md`) are
  coordinator-owned and reported for merge.
- A digest/batching mode (one message per watcher per run) would be a separate
  change; this ADR intentionally sends one message per revision.
