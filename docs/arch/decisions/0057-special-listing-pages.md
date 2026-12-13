# ADR 0057: Remaining maintenance and report special pages

- Status: Accepted
- Date: 2026-12-14
- Supersedes: none

## Context

The MediaWiki feature survey (`docs/arch/mw-feature-survey.md`) lists a set of
maintenance and report special pages that Djanki still lacked: `PrefixIndex`,
`RandomInCategory`, `RandomInNamespace`, `RandomRedirect`, `DeadendPages`,
`AncientPages`, `FewestRevisions`, `WithoutInterwiki`, `ListAdmins`, `ListBots`,
`TrackingCategories`, `UnpatrolledPages`, `PagesWithProp`, `Uncategorized
Categories`, `UncategorizedTemplates` and `UncategorizedImages`. The special-page
framework already provides declarative listings, shared pagination, filters,
permission checks and a common table renderer, so duplicating that machinery for
each page would be wasteful.

## Decision

1. **Listings extend the declarative catalogue.** Every tabular report is a
   `Listing` registered in `apps/special/services/catalog/`. The generic web view
   keeps 50-row pagination, the `core.read` gate and an optional
   `required_action`. Page-based sources call `apply_visibility`, so suppressed
   pages and revisions stay hidden from callers without review rights. Deleted
   pages are excluded.
2. **Random pages are bespoke redirects.** `RandomInCategory`,
   `RandomInNamespace` and `RandomRedirect` cannot be paginated tables. They are
   small views that build a visible queryset from the category projection, a
   namespace or the redirect projection, pick one row at random, and redirect to
   its canonical title. They are linked from the special index Tools section.
3. **Interwiki detection uses the existing link projection.** Interwiki links are
   already projected as `LinkBinding` rows whose normalized target is
   `prefix:target`. `WithoutInterwiki` reads the `InterwikiPrefix` registry and
   treats only links whose prefix is registered as interwiki links. An empty
   registry means every page qualifies.
4. **Unpatrolled pages require patrol.** `UnpatrolledPages` lists only unpatrolled
   current revisions and sets `required_action="patrol"`; the shared view returns
   403 for callers without `core.patrol_revision`. Suppressed rows still follow
   `apply_visibility`.
5. **Page properties are a narrow projection.** Djanki stores page properties in
   the JSON properties slot, not a MediaWiki `page_props` table. `PagesWithProp`
   therefore reads two persisted keys: `defaultsort` maps to
   `properties.default_sort_key`, and `displaytitle` maps to an optional
   `properties.display_title` key. Candidates are pre-filtered in SQL by the JSON
   key text and then verified by parsing the properties slot. Unknown property
   names return an empty result. A future dedicated projection can replace this
   without changing the route.
6. **Tracking categories are projected rows.** `TrackingCategories` aggregates
   active `CategoryBinding` rows marked `is_tracking`, counting only member pages
   the caller may see. Uncategorized category/template/image reports reuse the
   active `CategoryBinding` and `TitleBinding` projections.
7. **No new permissions or write paths.** All pages require `core.read`, except
   `UnpatrolledPages` which additionally requires `core.patrol_revision` through
   the existing action map. `ListAdmins` and `ListBots` are ordinary read-only
   reports over the `sysop` and `bot` groups.

## Consequences

- The added pages reuse the catalogue, cell renderers and visibility filters, so
  styling, pagination, filters and permission behaviour stay consistent.
- `PagesWithProp` is intentionally narrower than MediaWiki: it exposes
  `defaultsort` and an optional `displaytitle` property key, not arbitrary
  `page_props`. Its SQL pre-filter is an optimisation, not a projection
  guarantee; parsing the properties slot remains the source of truth.
- `WithoutInterwiki` depends on the link projection being current, just like
  wanted/lonely-page reports. `rebuild_link_bindings` repairs drift.
- Random pages redirect rather than render, matching MediaWiki, and return 404
  when no visible candidate exists.
- No migrations, dependencies or new permission rows were introduced.

## Tests

`apps/special/test_listing_pages.py` covers catalogue registration, each new
listing (including a non-empty case), permission-hidden cases
(`UnpatrolledPages`, suppressed pages across every page-based report), the narrow
property projection, tracking-category visibility, the three random routes and
the special-index links.
