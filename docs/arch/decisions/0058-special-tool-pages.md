# ADR 0058 — Tool special pages: merge history, compare, expand, purge and API help

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0020](0020-typed-hooks-and-plugin-host.md),
  [ADR 0039](0039-cite-and-syntaxhighlight.md)

## Context

Djanki already renders a broad catalogue of read-only special-page listings and a
set of bespoke tools (page information, citation, category tree, statistics,
namespaces, interwiki and XML import/export). The MediaWiki editor toolkit still
lacked five pages that administrators and editors reach for during cleanup and
debugging:

- **Special:MergeHistory** — fold a cut-and-paste fork's older history back into
  the page that continued it, without disturbing that page's current content.
- **Special:ComparePages** — compare two pages or two specific revisions side by
  side.
- **Special:ExpandTemplates** — inspect what a wikitext fragment expands to
  before saving it.
- **Special:Purge** — ask the wiki to rebuild a page's rendered output.
- **Special:ApiHelp** — a readable index of the implemented MediaWiki action API
  modules and the generated REST reference.

Every write path must stay in `apps/core/services`, every browser write must be
CSRF protected, and no new permission should be invented. Djanki has no
persistent page render cache: rendering happens on each read, and the only caches
are the per-transaction parser memo and the interface-message cache.

## Decision

### MergeHistory

`apps.core.services.moves.merge_history()` is the only write path and the browser
view orchestrates it. It implements a documented **safe subset** of MediaWiki's
history merge because Djanki revisions are immutable rows with a per-page
`page_rev_number` sequence and a unique `(page, page_rev_number)` constraint:

1. The caller chooses a cutoff revision on the source page.
2. Only revisions at or before that cutoff move. The cutoff must be **older than
   the source's current revision**, so the source always keeps a current
   revision and can be soft-deleted through the ordinary `delete_page()` path.
3. The selected prefix is re-parented onto the destination: moved rows receive
   the destination's lowest revision numbers, the destination's existing rows
   shift up, and `parent_revision` is rebuilt across the combined chain.
4. Every moved revision must be **older than the destination's oldest revision**.
   This keeps the destination's current revision the newest point in its own
   history, so `current_revision` and its content are untouched.
5. The destination's current revision acts as `base_revid`; a stale value raises
   the standard `EditConflict`.
6. The source is soft-deleted with `delete_page()`, then one
   `page.merge_history` operation-log row records the source page, source title,
   moved count, cutoff and whether the source was deleted.

Renumbering is done in three atomic phases to avoid transient unique-constraint
collisions: moved rows are parked at a far-away sentinel number, the destination's
originals shift upward highest-first, and the moved rows then receive their final
low numbers. The service requires `core.delete_page` on the source and
`core.edit_page` on the destination, and rejects deleted/suppressed pages and
suppressed current revisions. No model, migration or permission is added.

### ComparePages

`/special/compare-pages/` takes a title (current revision) or an explicit
revid/slug for each side, checks read permission and revision visibility, and
renders the main-slot unified diff from the existing
`apps.core.services.diff.diff_revisions()` as two aligned columns. Removed lines
appear only on the left, added lines only on the right, and context/hunk rows on
both. Chinese-variant conversion is applied to the diff text, matching the
existing browser diff.

### ExpandTemplates

`/special/expand-templates/` is a POST form. It calls
`expand_templates_with_tracking()` with the requesting user and an optional
context title, then shows the expanded source and any tracking categories. It
saves nothing. The transclusion service's existing expansion-count, output-size
and wall-clock budgets apply; the form adds a 200,000-character input cap before
expansion starts. Template reads still go through the normal per-page read
check inside the transclusion service.

### Purge

`/special/purge/` re-renders the current revision through the same template and
parser path as a read and discards the output. Because no persistent page render
cache exists, the response explicitly states that there was no cached entry to
invalidate and that the next read will render again. The page is a POST form with
CSRF protection and requires read permission; it adds no new cache or dependency.

### ApiHelp

`/special/api-help/` links the generated REST documentation at `/api/docs/` and
lists the MediaWiki action API modules derived directly from
`MediaWikiActionSerializer`: the accepted `action` choices, query props, revision
props, image-info/page-image props, meta modules, list modules and tag props.
Deriving the lists from the adapter's declared sets means the help page cannot
drift from what `/api.php` actually accepts.

### Surfaces and permissions

| Route | Permission | Writes |
| --- | --- | --- |
| `/special/merge-history/` | `core.read` + `core.delete_page`; source delete and destination edit rechecked in the service | yes |
| `/special/compare-pages/` | `core.read` per side | no |
| `/special/expand-templates/` | `core.read` | no |
| `/special/purge/` | `core.read` | no |
| `/special/api-help/` | `core.read` | no |

All write forms carry `{% csrf_token %}`. MediaWiki-style aliases
(`/wiki/Special:MergeHistory`, `ComparePages`, `ExpandTemplates`, `Purge`,
`ApiHelp`) redirect to the canonical routes; `Special:Purge` preserves its query
string. The special index gains Tools entries for the read-only pages and a
delete-gated entry for MergeHistory.

## Consequences

- A cut-and-paste split can be repaired without inventing new revision rows or
  changing the surviving page's content, and the destination history keeps a
  coherent parent chain for `diff=prev`.
- The merge subset deliberately rejects two situations a full MediaWiki merge
  would handle (moving the source's current revision, and interleaving source
  revisions among destination revisions). Those cases would either orphan the
  source page's current pointer or make the destination's current revision stop
  being the newest in its history; rejecting them with a clear validation error
  is safer than silently producing an incoherent history.
- Expanding and purging are bounded and side-effect free; they cannot be used to
  write revisions or bypass template read checks.
- API help stays correct as the adapter evolves because it reads the declared
  serializer sets rather than maintaining a second list.

## Rejected alternatives

- **Moving every source revision, including the current one.** It would leave the
  source's `current_revision` pointing at a revision owned by the destination, or
  require a second bespoke deletion path that bypasses `delete_page()`.
- **Interleaving moved revisions by timestamp.** It can make the destination's
  current revision stop being the newest history row, which confuses `diff=prev`
  and the current-revision contract.
- **A real page render cache plus purge.** Out of scope for this change; the
  purge page documents the current no-cache behavior instead of introducing a
  cache and its invalidation surface.
- **Hard-coded API module lists.** They would drift from the adapter's accepted
  parameters; the help page derives them from the serializer instead.
