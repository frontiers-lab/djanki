# 0049 — Grouped recent changes and live updates

- Status: Accepted
- Date: 2026-12-13
- Spec: Workstream RC (grouped recent changes and live updates)
- Extends: [ADR 0037](0037-recent-changes-log-rows.md)

## Context

`/recent-changes/` already merges revisions and operation-log rows into one
newest-first stream with MediaWiki-style filters (ADR 0037). Two gaps remain
for readers who watch a busy wiki:

- A single page that receives many edits floods the flat stream and pushes
  every other page out of view. MediaWiki's grouped recent changes collapses
  those rows per page, but Djanki had no grouping mode.
- The page is a snapshot. A reader had to reload to notice new activity, and
  the codebase has no push transport (no SSE or WebSocket) and does not want
  one for this feature.

Both changes are read-path presentation concerns. They must reuse the existing
visibility pipeline, never expose suppressed, deleted or hidden material, keep
all filters and byte deltas, and add no migration or dependency.

## Decision

### Grouping is a projection over the shared stream

`apps.special.services.recent_changes` gains two pure pieces:

- `group_recent_change_rows(rows, preview=5)` keys each `RecentChangeRow` by
  page or log target. Page-backed rows (revisions and page/revision log
  targets) share the key `("page", page_id)`, so an edit and a move of one page
  land in one group. User, file and IP targets use their target id, falling
  back to namespace and title for IP rows, which carry no id. Groups are
  ordered by their newest row's existing `(timestamp, kind, id)` sort key, and
  rows inside a group stay newest first.
- Each group exposes `count`, the always-visible `rows` preview (five by
  default) and the `remaining` rows rendered inside a native
  `<details>/<summary>` disclosure. The disclosure needs no JavaScript.

`RecentChangesGroupPage` mirrors the Django-`Page` surface (`number`,
`has_next`, `paginator.num_pages`, …) but its `paginator.count` is the number
of groups. `limit` therefore selects groups per page in grouped mode, while
`total_rows` keeps the change count for display. `merge_recent_changes` and
the flat stream are untouched, so the RSS feed, the REST API and the MediaWiki
adapter keep their existing semantics.

### Bounded scan and count semantics

`group_recent_changes()` reads at most `GROUPED_SCAN_LIMIT` (2000) newest
merged rows. This bound keeps grouped pages cheap and still makes the group
order exact: a group whose newest row lies below the cut cannot rank above any
group whose newest row was seen inside the window. `count` and the preview are
relative to that newest window; `truncated` reports when matching rows exist
below it. Computing global per-group counts would need a second grouped query
per source and is not worth the cost for a browsing surface.

### Browser surface

- `/recent-changes/?group=page` switches to grouped output. The "Group by
  page" checkbox is part of the existing GET filter form, so applying filters
  keeps it. Every existing filter (`days`, `limit`, `namespace`, `user`,
  `tag`, `logtype`, the hide flags and `since=last`) is parsed once by
  `_recent_changes_filter_state()` and used by both the page and the live
  endpoint.
- Grouped rows use one shared row partial (`webui/_recent_change_rows.html`)
  so byte deltas, tags, flags, patrol and rollback forms are identical to the
  flat table.

### Live updates

`GET /recent-changes/updates/?since=<ISO-8601>&<filters>` returns
`{"rows": [...], "latest": "<ISO-8601>"}`.

- It requires the same `read` permission as the page. A caller without it gets
  a `403` JSON error; with anonymous reading disabled that includes anonymous
  callers.
- It reuses `_recent_changes_filter_state()` and `merge_recent_changes()`, so
  suppression, deletion, namespace, user, tag, log and block visibility are
  exactly the page's rules. Rows are serialized from the same row builders
  that the template uses.
- `since` is mandatory and validated with `parse_datetime`; a missing or
  invalid value is a `400`. The effective lower bound is the later of `since`
  and the `days` window so a poll cannot widen the page's time filter. Rows at
  exactly `since` are excluded with a strict comparison, which is why the
  client advances its cursor to the returned `latest`.
- `limit` is bounded to 1–100 and defaults to 50. `latest` is the newest row
  timestamp in the response, or the supplied `since` when nothing changed.
- `djanki.js` polls every 30 seconds while the "Live updates" checkbox is on,
  stops when the document becomes hidden, resumes on visibility, and shows a
  "new changes are available" notice with a refresh action. It does not render
  rows client-side: the notice is the deliberate lightweight option, and the
  refresh reuses the server-rendered stream. No SSE or WebSocket is involved.

### MediaWiki adapter stays flat

`list=recentchanges` is not given a group parameter. MediaWiki's API returns a
flat `recentchanges` list and has no grouped analogue; adding a Djanki-only
parameter would fork the client contract for a presentation nicety. Grouping is
documented as a browser-only choice, and `rctype`, `rclogtype`, `rcshow`/
`rchide`, continuation and fields are unchanged.

## Consequences

- Grouped mode costs one bounded scan plus the usual two counts. A mixed group
  page adds no per-row queries.
- Group counts reflect the newest scanned window rather than all history; the
  `truncated` flag makes that honest. This is the accepted trade-off for a
  bounded read.
- Live polling adds one JSON request per open tab every 30 seconds and none
  while the tab is hidden. It can report "new changes" but never changes what
  the server considers visible.
- The filter bar gains new interface keys ("Group by page", "Live updates",
  "Show all %(count)s changes", "groups", "New changes are available.",
  "Refresh"), which the interface-message extractor must register in the same
  change.
- No migration and no new dependency.
