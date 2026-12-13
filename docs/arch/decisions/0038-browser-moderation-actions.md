# 0038 — Browser moderation actions for deletion, protection and suppression

- Status: Accepted
- Date: 2026-12-13
- Spec: browser moderation workstream

## Context

The domain services already implemented soft deletion, restoration, structured
protection and revision suppression, and the REST API exposed delete, restore
and protect. The browser surface offered none of them. That left the most common
administrative work — deleting a page, restoring it, protecting a title and
hiding a revision — dependent on the API or the Django shell. Revision
suppression was also read-only in the browser: history and permalinks hid
suppressed rows correctly, but a permitted reviewer had no way to change the
flag.

Two details made a naive browser form insufficient:

1. Deleting a page releases its active `TitleBinding` rows. After deletion the
   ordinary `resolve_title()` path cannot find the page, so an undelete form
   keyed only by title has nothing to resolve. The released binding history is
   the rebuildable record of that title's former page.
2. Suppression targets a revision, while the optimistic-concurrency marker in
   this codebase is the page's current revision. The concurrency base must
   therefore be the page's current revision, not necessarily the target
   revision.

The existing constraints still apply: writes go through core services inside
transactions, browser views stay thin, `base_revid` protects mutations, every
user-facing string is translatable, and deleted or suppressed material never
leaks to callers without the matching right.

## Decision

1. **Browser routes call the existing services.**
   - `GET|POST /delete/{title}` renders a reason form with hidden `base_revid`
     and calls `delete_page()`; it requires object-level `core.delete_page`.
     Success redirects home with a flash message. A stale base re-renders the
     form with `409`, preserving the reason and writing nothing.
   - `GET|POST /undelete/{title}` resolves the deleted page through
     `selectors.find_deleted_page()`, renders the same reason/base form and
     calls `restore_page()`. It requires `core.delete_page` through the
     `restore` action. A stale base re-renders with `409`; a reclaimed title
     surfaces the service's `TitleConflict`. Success redirects to the restored
     canonical page.
   - `GET|POST /protect/{title}` exposes edit, move and create levels
     (`open`, `autoconfirmed`, `sysop`), one optional expiry and a reason. It
     always submits all three actions to `protect_page()`, so choosing `open`
     removes a row, and requires `core.protect_page`.
   - `POST /suppress/{revision_id}` accepts `suppressed=true|false` plus an
     optional reason. It requires `core.suppress_page`, passes the page's
     current revision as `base_revid`, and redirects to a safe `next` target
     (the revision permalink by default). `suppress_revision()` gained optional
     `base_revid` and `reason` parameters so the route does not invent a second
     write path.
2. **Deleted pages are discoverable.** `/special/deleted-pages/` is a declarative
   listing over `Page.objects.filter(is_deleted=True)`. It annotates each page
   with its newest primary title binding, shows the deletion timestamp and links
   to the undelete form. The listing requires `core.delete_page`, so readers do
   not learn deleted titles from it. The special index already renders every
   registered listing. A permitted reader who visits a deleted title also sees a
   restore action in the missing-page view; viewers without the right see the
   ordinary 404.
3. **Action links stay in the existing surfaces.** The page More menu gains
   Delete and Protect for permitted callers; the file description page gains the
   same actions in its action row. History rows and revision permalinks gain a
   compact CSRF-protected Suppress/Restore form for callers who may suppress. No
   new JavaScript or second navigation model is introduced.
4. **REST parity.** `POST /api/v1/revisions/{lookup}/suppress` accepts
   `{"suppressed": bool, "reason": optional}` and returns the brief revision
   summary. It uses the same service and passes the current revision as the
   concurrency base, so a concurrent edit returns `409 edit_conflict`. All
   permission checks remain in the service.
5. **Tests.** Browser tests cover permission denial, CSRF enforcement, stale
   delete conflicts, protection levels and expiry, delete/restore round trips
   through the listing, and suppression visibility plus toggling. API tests cover
   the suppression endpoint, reader denial and the hidden revision read.

## Consequences

- Operators no longer need the API or a shell for the four common moderation
  actions; every write still flows through the core services and their hooks,
  tags, permission and concurrency checks.
- Deleted-title lookup is a read helper, not a new writable projection. It
  assumes the binding history has not been physically truncated, which is already
  a title-projection invariant.
- Suppression now accepts an optional base revision. Existing internal callers
  that omit it keep working, but browser and REST callers always supply it.
- The suppression event payload gains an optional `reason` key. Consumers must
  tolerate additive event fields, as with other versioned events.
- No migration is required: the feature uses existing `Page`, `Revision`,
  `TitleBinding`, `PageProtection` and `ProtectionLog` tables.
