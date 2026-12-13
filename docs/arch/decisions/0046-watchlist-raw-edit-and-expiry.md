# 0046 — Raw watchlist editing and watch expiry

- Status: Accepted
- Date: 2026-12-13

## Context

Djanki's watchlist covered the common paths — watch/unwatch from a page,
`/watchlist/`, `/watchlist/pages/`, `POST/DELETE /api/v1/pages/{id}/watch`,
`GET /api/v1/watchlist/`, MediaWiki `action=watch` and `list=watchlist` — but it
was not at parity with MediaWiki in three respects:

- **No raw editing.** MediaWiki offers `Special:EditWatchlist/raw`, where a user
  pastes a list of titles to add or remove in bulk. Djanki only had per-page
  toggles, so rebuilding a watchlist or pruning it in bulk meant many requests.
- **No clearing.** There was no way to empty the whole watchlist in one action.
- **No expiry.** MediaWiki watch entries can be given an expiry (or an infinite
  duration, the default). Djanki's `Watch` rows never expired, so temporary
  interest (a watch kept during a maintenance window, for example) had to be
  cleaned up manually.

The model already stores one row per `(user, page)` with a unique constraint.
Deleting a row loses the `created_at` ordering, and a bulk re-add would churn
`created_at`, so expiry was added to the row rather than encoded by deleting it.

## Decision

1. **Nullable expiry on the row.** `user.Watch` gains
   `expires_at = DateTimeField(null=True, blank=True)`. `null` means "never
   expires", which is the default and preserves every existing row's meaning.
   Expired rows are **kept**; read paths treat them as absent, and a later watch
   reuses the same row (no duplicate insert, `created_at` is preserved).
   Migration `user.0015_watch_expires_at` only adds the column and is reversible.
2. **Expiry semantics.** A watch is active when `expires_at IS NULL OR
   expires_at > now()`. The comparison uses one captured instant per query through
   `unexpired_watch_q()`. Every read path applies it:
   - `is_watching`, `watchlist_pages` and `watchlist_entries`;
   - the watchlist email sweep (`notify_watchlist_changes`);
   - protection-expiry recipients (`_candidate_users`);
   - recent-change watch emphasis (`revision_rows(with_watched=True)`).
   All writes remain in `apps.user.services.watchlist` inside
   `transaction.atomic()`.
3. **Service surface.** `watch_page`/`toggle_watch` accept
   `expires_at: datetime | None`; passing `None` means no expiry.
   `set_watchlist_expiry()` sets or clears one existing watch and rejects past
   timestamps with `InvalidWatchExpiry`; a missing watch raises `WatchNotFound`.
   `renew_watchlist(days=...)` sets the expiry to `now + days` and returns it.
   `clear_watchlist()` deletes every row for the caller. The services are shared
   by the browser, REST and MediaWiki surfaces; no new permissions are required
   because a watch only concerns the caller's own account.
4. **Raw editing.** `edit_raw_watchlist(user, titles, remove=False)` normalizes
   each line with `normalize_title` (so `Namespace:Title`, underscores and
   case rules behave like every other title path), resolves the active
   `TitleBinding`, and reads the page for visibility. Blank lines are ignored and
   duplicate lines are collapsed by `(namespace, key)`. Resolvable lines are
   added or removed; invalid, missing or unreadable lines are reported per title.
   Every successful write commits in one transaction, while per-title failures do
   not abort the batch. The result is `added`/`removed`/`unchanged`/`invalid`.
   Watching requires an existing `Page`, so a title that has never existed cannot
   be watched (unlike MediaWiki, where a watch can precede creation).
5. **Browser routes.**
   - `GET/POST /watchlist/raw/` renders a one-title-per-line textarea with add
     and remove modes and shows the per-title outcome.
   - `POST /watchlist/` with `action=clear` empties the watchlist behind a
     confirmation prompt.
   - `POST /watch/…` accepts `days=N` or an ISO `expiry` field, and the watched
     pages list shows each row's expiry plus a date input, a "renew 30 days"
     button and a "never expires" button. Date-only input expires at the end of
     that day in the active timezone; blank/infinite means no expiry.
6. **REST.** `POST /api/v1/pages/{id}/watch` validates an optional ISO-8601
   `expires_at` (null/absent = infinite) and echoes it in the response.
   `GET /api/v1/watchlist/` uses `WatchedPageSerializer` to add `expires_at` to
   each row (annotated with a subquery so it stays one query). Permission checks
   are unchanged.
7. **MediaWiki adapter.** `action=watch` reuses the existing `_parse_expiry`
   helper, so `expiry` accepts ISO-8601 or `infinite`/`never`; the response
   reports `expiry`. `list=watchlist` rows report `expiry` as an ISO timestamp or
   `"infinite"`.

## Consequences

- Existing watchlists keep working unchanged: all existing rows have
  `expires_at = NULL` and are permanent.
- Expiry is evaluated at read time, so no cron job is needed to expire watches.
  Expired rows are dormant, not deleted; `clear_watchlist` or a future pruning
  command can remove them.
- Race behaviour matches the existing unique constraint: concurrent watch/unwatch
  calls converge on one row, and SQLite's `select_for_update` no-op is unchanged.
- The notification sweeps now skip expired watches without sending or recording a
  notice, so re-adding a watch later re-enables mail.
- Raw editing reports failures per title instead of returning a single error, so
  one typo does not discard the rest of a pasted list.

## Rejected alternatives

- **Deleting rows on expiry.** Expiry would race request traffic (a cron job or a
  lazy delete on read would write during GETs) and lose `created_at`. A nullable
  column makes the read predicate explicit and cheap.
- **A separate `WatchExpiry` table.** Expiry is one value per watch; a second
  table would add a join to every watchlist and notification query for no history
  requirement.
- **Watching non-existent titles.** `Watch` has a `Page` foreign key and the
  watchlist joins visibility rules on pages. Supporting pre-creation watches
  would require a title-key model change, which is out of scope.
- **A Django form for the raw editor.** The input is one free-form textarea and
  the service already owns normalization and per-title reporting; a form would
  duplicate the parsing without adding validation.
- **Letting an expired row block a re-watch.** `watch_page` updates the existing
  row's expiry, so watch-on-edit and explicit watches reactivate a dormant entry
  instead of silently doing nothing.

## Follow-up

- Shared index rows (`docs/todo.md`, `docs/routes/index.md`,
  `docs/arch/decisions/index.md`, `docs/zh-Hans/**`, `CLAUDE.md`) are
  coordinator-owned and reported for merge.
- A pruning command for long-expired watch rows would be a separate change; the
  expiry column is sufficient for correctness without one.
