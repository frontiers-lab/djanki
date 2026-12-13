# 0067 — Recent-changes filters and bookmarks

- Status: Accepted
- Date: 2026-12-14
- Spec: Workstream recent-changes parity
- Extends: [ADR 0037](0037-recent-changes-log-rows.md), [ADR 0049](0049-grouped-recent-changes-and-live-updates.md)

## Context

The merged recent-changes stream already supports MediaWiki-style hide flags,
namespace/user/tag filters, grouping and live polling, but four parity gaps
remained:

- No explicit time range. `days` is a rolling window, so a reader cannot ask for
  "yesterday" or pin a start and end timestamp.
- No `subpageof`: a busy parent page's subpages cannot be isolated, and a plain
  title-prefix match would wrongly include `Docu` when filtering `Doc`.
- Category membership lives in the immutable `properties` slot (ADR 0022, see
  [0022](0022-browser-content-and-property-editing.md)), not in a separate
  categorization change record, so MediaWiki's `hidecategorization` had no direct
  equivalent.
- The site had no retained-history bound; nothing stopped `days=3650` from
  scanning a decade of revisions, and there was no `$wgRCMaxAge` equivalent.
- Syndication was RSS-only.
- Readers could not save a filter or mark rows of interest.

All of these are read-path concerns. They must reuse the shared visibility
pipeline, keep counts and paging exact, avoid new dependencies, and not leak
suppressed, deleted or hidden rows.

## Decision

### Explicit time range

`RecentChangesFilters` gains an inclusive `until` upper bound next to the
existing `since` lower bound. Both sources apply it (`created_at__lte`) after the
existing `since` filter, so revisions and operation-log rows stay consistent.

`from` and `to` accept either an ISO-8601 timestamp or a `YYYY-MM-DD` date.
Date-only `from` starts at the beginning of that day; date-only `to` ends at the
last instant, so the whole day is included. The effective lower bound is the
later of the `days` window and `from`, which means a range can narrow but never
widen the configured history. `since=last` uses the same `max(last_visit,
from)` rule. Invalid input is a `400` from the browser route and an
`invalid_filter` JSON error from the live endpoint.

The MediaWiki adapter maps `rcstart` to the upper bound and `rcend` to the lower
bound, matching MediaWiki's enumerate-backwards semantics. Date-only `rcstart`
also covers the whole day and date-only `rcend` starts at the beginning of the
day.

### Subpage filtering

`subpageof=Title` is normalized with `apps.core.titles.normalize_title`, then
matched against active primary `TitleBinding` rows whose normalized key starts
with `key + "/"`. This gives namespace awareness and slash-boundary semantics for
free: `Doc` matches `Doc/Child` and `Doc/Child/Grand`, but not `Doc`, `Docu` or
`Talk:Doc/Child`. Operation-log page and revision targets apply the same page-id
set, so moves and patrols of subpages are filtered too. A malformed title is a
`400`.

### `hidecategorization` as a property-slot approximation

Every edit writes exactly one `main` and one `properties` slot. A property-only
edit reuses the parent's main `Content` row. The filter therefore annotates each
revision with its main and parent-main `content_id` and excludes rows where they
are equal and a parent exists. This is a database filter with two scalar
subqueries, so `COUNT`, offset paging and merged ordering remain exact.

The approximation is deliberate and documented: a revision that changes only
categories, aliases, infobox fields or file metadata is hidden, while any edit
that also changes body text is kept. Parsing the canonical JSON slot in Python
would distinguish category keys, but would force post-query filtering and make
the pager counts wrong. MediaWiki's own concept ("categorization change") has no
separate row in this content model, so the property-slot definition is the
closest exact database-level equivalent. Log rows are never affected.

### History bound

`DJANKI_RC_MAX_AGE_DAYS` (environment variable of the same name, default 90) is
the `$wgRCMaxAge` equivalent. The view clamps `days` to this value, offers only
day options that fall inside it, and displays the retained bound as a hint. The
setting is read through `recent_changes_max_age_days()`, which clamps to at
least one day and falls back to 90 for a malformed value. Explicit `from`/`to`
ranges can still describe older dates, but the `days` component of the query
keeps the scan bounded.

### Atom feed

`RecentChangesAtomFeed` subclasses the shared RSS feed item renderer and sets
`feed_type = Atom1Feed`. It is routed at `/recent-changes/feed/atom/`, and
`/recent-changes/feed/?format=atom` dispatches to the same class. Both keep the
existing anonymous visibility and 50-item bound. No feed library or dependency is
added beyond Django's built-in `Atom1Feed`.

### Bookmarks and highlight rules

A signed-in reader can save the current filter string under a name and attach one
simple rule: `title`, `namespace` or `tag` → CSS class. The saved query is
sanitized against an allow-list of recent-changes parameters (`page` and
`highlight` are never stored), and the CSS class must match
`^[A-Za-z_-][A-Za-z0-9_-]{0,63}$`, so it is safe in a template attribute.
Applying a bookmark is an ordinary GET link to the stored query plus
`highlight=<id>`; the view loads the row only for its owner and the row partial
adds the class. Title and namespace patterns match case-insensitively anywhere in
the value; a tag pattern must equal a tag name.

**Storage choice.** `UserPreferences` is a table of typed columns and has no JSON
column; adding one would require a migration just as a small model does, while
also putting a variable-length rule list into a settings row. A dedicated
`apps.user.models.RecentChangesBookmark` therefore stores `query`,
`highlight_field`, `highlight_pattern` and `highlight_css_class`, with a unique
`(user, name)` constraint and owner-scoped queries. It is migration
`user.0017_recent_changes_bookmarks`, depending on `0015_watch_expires_at` as
specified for this workstream. The alternative JSON-in-preferences plan was not
possible without a migration, so the small-model fallback was chosen.

### Rendering and visibility

Rows already pass through the shared merge and visibility selectors. The new
filters are parsed once in `_recent_changes_filter_state()`, so the live-updates
endpoint applies the same rules. Bookmarks are visible and deletable only by
their owner; another user's `highlight` id is ignored. The browser route handles
POST for save/delete and keeps GET for rendering.

## Consequences

- Time ranges, subpage isolation, the history bound, Atom and bookmarks work on
  the browser page; `rcstart`/`rcend` and `categorization` work in the MediaWiki
  adapter.
- `hidecategorization` is intentionally broader than "categories only" and is
  documented as such. A future change record that distinguishes property keys
  could narrow it without changing the filter contract.
- One user migration (`0017`) is added. No new dependency, no change to the
  shared row model, and no change to the REST or other MediaWiki modules.
- New UI labels that do not exist in the interface message registry are plain
  English, because `locale/**` and the registry are coordinator-owned; they can
  be translated in a follow-up without changing behaviour.
