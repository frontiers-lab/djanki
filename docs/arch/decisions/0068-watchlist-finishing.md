# 0068 — Watchlist finishing: watermark, private feed and row actions

- Status: Accepted
- Date: 2026-12-14

## Context

The watchlist reached raw editing, expiry and email notifications in
[ADR 0046](0046-watchlist-raw-edit-and-expiry.md), but four gaps remained:

- **No "changes since last visit".** `/recent-changes/?since=last` already used
  `UserPreferences.rc_last_visit`, while `/watchlist/` always showed a `days`
  window. A reader returning after a short absence could not separate new
  watched-page changes from ones already seen.
- **No way to poll the watchlist from a feed reader.** The only watchlist
  surfaces required a browser session.
- **No per-row moderation.** Recent changes and history offered patrol and
  rollback, but a reader who noticed an unpatrolled or bad edit on the watchlist
  had to open the page history separately.
- **Raw-editor feedback was terse.** An invalid line was echoed verbatim, and
  there was no way to watch every page linked from a page the reader was
  auditing.

The preference model stores typed columns rather than a JSON blob, so state that
must survive across devices needs a field (or a model). The watchlist is
per-account, so a session-only watermark would not satisfy "since my last visit"
on a second device.

## Decision

1. **Per-account watermark on `UserPreferences`.**
   `watchlist_last_visit = DateTimeField(null=True, blank=True)` is the
   watermark. `apps.user.services.preferences.touch_watchlist_visit(user,
   seen_at=None)` creates the row when needed, stores the instant and returns
   it. `watchlist_defaults()` exposes it as `last_visit`.
   `/watchlist/?since=last` filters `created_at > last_visit` (no day window),
   rows newer than the watermark carry an `unread` chip, and only
   `POST /watchlist/` with `action=seen` advances the watermark. Opening the
   list never marks anything read, so a refresh does not hide changes the reader
   has not acknowledged. When no watermark exists the toggle is hidden and the
   ordinary `days` window applies.
2. **Hashed, revocable feed token.** `issue_watchlist_feed_token(user)` generates
   32 random bytes with `secrets.token_urlsafe` and stores only
   `SHA-256(token)` in `UserPreferences.watchlist_feed_token_hash`. The raw token
   appears once in the preferences response (with `Cache-Control: no-store`) and
   in the feed URL; it is never persisted or logged. A deterministic digest lets
   `watchlist_feed_user(token)` find the owner with one indexed lookup.
   Re-issuing replaces the digest and invalidates the old URL;
   `revoke_watchlist_feed_token` clears it. The lookup also requires an active,
   non-deleted account, so a deactivated or soft-deleted owner's feed returns
   `404`.
3. **`GET /watchlist/feed/<token>/` (`WatchlistFeed`).** The feed uses
   `watchlist_pages(owner)` for read visibility and the owner's
   `watchlist_days`, `watchlist_limit`, `watchlist_hide_minor` and
   `watchlist_hide_bots`. It always filters `deleted=False` and
   `suppressed=False`, so deleted or suppressed revisions never leak even to an
   owner with suppression rights (matching the browser watchlist). Items link to
   revision permalinks and use the edit summary as the description.
4. **Per-row patrol and rollback.** `_revision_rows` now emits `patrolled`,
   `can_patrol` and the existing `can_rollback`/`rollback_title`/`rollback_user`
   fields. The watchlist table renders the shared
   `/patrol/{revision_id}` and `/rollback/{title}` forms only when the caller
   holds the global right and, for rollback, the revision is current and has an
   account author. Both services re-check page protection, blocks and history;
   the row visibility is only a convenience, not the enforcement point.
5. **Raw-editor improvements.** Each `edit_raw_watchlist` failure entry now
   carries `normalized` beside `title`, and the template shows the normalized
   title when it differs from the raw line. A second form on `/watchlist/raw/`
   posts `action=watch_linked` with a `source` title;
   `watch_linked_pages(user, source_page)` reads active `LinkBinding` rows of
   kind `link`, resolves each through the active `TitleBinding`, checks read
   permission and watches every existing readable target. Missing or unreadable
   links are reported per title and do not abort the batch.
6. **Storage and migration.** A single user migration,
   `user.0018_watchlist_feed_and_watermark` (depending on
   `0015_watch_expires_at`), adds the two nullable/defaulted columns. No new
   model, index-only lookup table or dependency is introduced.

## Consequences

- The "since last visit" state follows the account across devices, which a
  session key could not do.
- The feed URL is a bearer secret: anyone holding it can read the owner's
  watched-page activity, so it is shown once and revocable. Revocation is
  immediate because every request resolves the digest; no cached session exists.
- The feed reuses the same visibility pipeline as the browser. A suppressed page
  or revision is excluded for every owner, and a token cannot widen the owner's
  read rights.
- Per-row actions do not add permissions or bypass services; a protected page
  still rejects a rollback exactly as it does from history.
- The raw link helper only covers `LinkBinding` rows, i.e. links extracted by
  the current rendering pipeline (including transclusion/template output); it
  does not fetch external pages.
- Existing preference rows default to `watchlist_last_visit = NULL` and an empty
  digest, so deployment changes no existing behavior.

## Rejected alternatives

- **Store the watermark in the session.** It would not follow the reader to a
  second device and would reset on sign-out.
- **Store the feed token in plaintext.** The token grants read access to a
  private activity stream; a database copy would be directly replayable. A
  deterministic digest keeps indexed lookup without that risk.
- **Use Django's salted password hasher for the token.** A salted hash cannot be
  looked up without scanning every row, so a URL request would become O(users).
- **Advance the watermark on every GET.** Refresh, back/forward cache and feed
  readers would silently mark unread changes as read. Explicit
  `action=seen` keeps the semantics user-driven.
- **A separate `WatchlistFeedToken` model.** Two scalar fields on the existing
  one-to-one preference row avoid a new table and join for a value with no
  history requirement.
- **Client-side-only unread emphasis.** The watermark must be comparable on the
  server so `since=last` can filter before pagination.

## Follow-up

- Coordinator-owned shared index files (`docs/todo.md`, `docs/routes/index.md`,
  `docs/arch/decisions/index.md`, `docs/zh-Hans/**`, `CLAUDE.md`) and the
  interface-message registry/locales are reported for merge; this workstream
  does not edit them.
- `watch all linked pages` follows only `KIND_LINK` bindings. Watching
  transcluded templates or red links is a possible later extension.
