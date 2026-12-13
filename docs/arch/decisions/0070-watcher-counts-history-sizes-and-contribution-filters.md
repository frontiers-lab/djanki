# ADR 0070 — Watcher counts, history sizes and contribution filters

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0005](0005-permission-ownership-and-object-checks.md),
  [ADR 0034](0034-tag-administration.md),
  [ADR 0046](0046-watchlist-raw-edit-and-expiry.md)

## Context

MediaWiki readers expect three small pieces of context that Djanki did not yet
surface:

1. how many accounts watch a page (MediaWiki `action=info` and
   `prop=info&inprop=watchers`);
2. the byte size of each revision and how much it changed relative to its parent
   (history rows, revision permalinks);
3. contribution listings narrowed by month/year or an explicit range, namespace,
   change tag, minor flag, top-edit status and deleted content.

Djanki already stores every input: `Watch` rows carry an expiry, `Content` stores
the canonical UTF-8 byte size, revisions link to their parent, and change tags are
projected per revision. The gaps were presentation and filtering, not storage, so
none of these features need a migration or a new permission.

At the same time, reuse matters more than three bespoke implementations. The
browser contributions page, `GET /api/v1/users/{id}/contributions/` and MediaWiki
`list=usercontribs` must agree on visibility, deleted content, suppressed
revisions and the new filters or the surfaces will drift.

## Decision

### Watcher counts

`apps.core.selectors.watcher_count(page)` counts unexpired `Watch` rows through
the shared `unexpired_watch_q()` predicate. Expired rows are retained for reuse
but never count. Only the count is exposed; watcher identities never leave the
watchlist service.

- `/special/page-info/` renders the count alongside the existing facts.
- REST page detail adds an additive `watchers` integer. The list endpoint keeps
  `null` and its constant query budget; only the detail serializer is given
  `include_watchers`. The count is computed after the page read check.
- MediaWiki `prop=info&inprop=watchers` returns the same number for both page and
  File titles.

The count is read-gated (`core.read` plus the page's own visibility) because it
is attached to a page the caller must already be allowed to read. No account
identity or per-watcher data is exposed.

### History byte sizes

`apps.core.selectors.annotate_byte_change(queryset)` annotates `main_size` and
`parent_size` with correlated subqueries over the stored `Content.size` and
derives a signed `byte_change`. A missing parent collapses to zero, so a first
revision reports its whole size. The browser history page adds a Size column
(`main_size` plus a signed delta, or `new` for the first revision) and the
revision permalink shows the same pair. Both use one query for the listing; the
permalink pays one extra lookup for the parent.

### Contribution filters

`apps.user.services.contributions` owns a frozen `ContributionFilters` value and
`contributions_queryset()`. It applies, in order:

- page visibility through `visible_pages()` (including deleted pages only when
  the caller holds the deleted-content review right);
- author or anonymous IP;
- `deleted` — only revision-deleted rows or revisions on soft-deleted pages,
  returned only to holders of `core.delete_page` / `core.suppress_page`;
  everyone else gets an empty queryset;
- suppression (`core.suppress_page`) as on every other read path;
- namespace, change tag (`revision_tags__tag__name`, de-duplicated), hide-minor,
  top-revision-only (`pk == page.current_revision_id`), and inclusive
  `start`/`end` bounds.

`resolve_contribution_bounds()` accepts `year`, `month` (`MM` with a year or the
HTML `YYYY-MM` form), `start` and `end`; a range and a month intersect. Date-only
ends cover the last microsecond of the day, so `start=2026-01-01&end=2026-01-31`
is inclusive. Naive values use the current timezone.

The web page, REST endpoint and MediaWiki module all call this service:

- Web: `namespace`, `tag`, `hideminor`, `top`, `deleted` (shown only to
  reviewers), `month`/`year`, `start`/`end`.
- REST: `namespace`, `tag`, `hide_minor`/`hideminor`, `top`/`top_only`,
  `deleted`, `year`, `month`, `start`, `end`, plus the legacy `before` bound.
- MediaWiki: `ucnamespace`, `ucstart`, `ucend`, `ucyear`, `ucmonth`, `uctag` and
  `ucshow=top|minor|!minor`.

Filters add no per-row queries: the tag join de-duplicates with `DISTINCT` and
everything else is a predicate on the same select.

## Consequences

- The three contribution surfaces share one visibility implementation, so a
  deleted or suppressed revision cannot leak through one entry point.
- Watcher counts and history sizes are additive fields; existing clients keep
  their payloads and the list endpoints keep their query budgets.
- No schema change, dependency or permission was added.
- The MediaWiki adapter remains a deliberate subset: `ucshow` accepts only the
  flags Djanki can honour, and unknown flags are ignored rather than emulated.
- Per-row size annotations rely on the stored `Content.size`; a future slot
  model that stops storing size would need this helper updated.

## Alternatives considered

- **Per-watcher data in page info.** Rejected: the watchlist is private, and the
  count is all MediaWiki's `inprop=watchers` returns.
- **Computing history sizes from content in Python.** Rejected: it would issue a
  query per row or load every body into memory; the stored size is exact.
- **Separate contribution queries per surface.** Rejected: three copies of the
  visibility and deleted-content rules would drift.
- **A new `core.view_watchers` permission.** Rejected for now; read access
  already gates the page, and adding a permission would require seeded groups.
