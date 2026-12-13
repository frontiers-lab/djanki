# ADR 0053 — PageImages and CiteThisPage parity

- **Status:** Accepted
- **Date:** 2026-12-13
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0021](0021-file-description-pages.md)

## Context

MediaWiki exposes a page's representative image through the PageImages
extension (`prop=pageimages`) and offers a citation helper at
`Special:CiteThisPage`. Djanki already stores file links in the parser facts and
projects their usage in `file.FileUsageBinding`, but it has no derived "page
image" and no browser citation surface.

Titles are not a stored column, an edit replaces the complete page snapshot, and
files can be moved, aliased, deleted and restored. Any representative image must
therefore come from the current main slot and resolve through the same name
machinery the renderer uses. Storing a pointer on `Page` would add another
projection to keep in sync on every edit, move and delete for a value that is a
pure function of existing state.

## Decision

### PageImages

`file.services.page_images.representative_image(page, user)` computes the image on
read:

1. Check `can(user, "read", page)`. A caller without read access gets `None`, so
   the helper never leaks file metadata for a suppressed or deleted page.
2. Parse the current main slot through the parser boundary: Markdown pages use
   `parse_markdown_facts()`, every other content model uses `parse_wikitext()`.
   This mirrors the renderer's own dispatch.
3. Walk the `images` facts in document order. Resolve the whole list once with
   `file.services.names.resolve_file_names()`, which follows description-page
   aliases and redirects and excludes deleted files.
4. Return the first link whose normalized title resolves to a live `File` as a
   `PageImage(title, url, width=None, height=None)`. The URL is the allowlisted
   inline media endpoint `/api/v1/files/{id}/inline/`.

External links, embedded non-File links, missing files and deleted files are
skipped naturally: they are either absent from the `images` facts or absent from
the resolver result. The cost is one parse plus the constant number of queries in
`resolve_file_names()`, independent of the number of links. No model, migration,
projection, rebuild command or hook is added.

Surfaces:

- **REST:** `GET /api/v1/pages/{id}/` adds `page_image`:
  `{"title", "url"}` or `null`. The list endpoint keeps the field `null` and does
  not compute it, so the page-list query budget stays constant. `width`/`height`
  are omitted because file records store no pixel dimensions.
- **MediaWiki:** `prop=pageimages` emits `pageimage` (the `File:` title) and the
  requested `piprop` keys `name`, `original` and `thumbnail` (default
  `thumbnail|original`). `original`/`thumbnail` carry an absolute `source` URL.
  Unknown `piprop` values are a `400`.

**Thumbnail limitation:** Djanki has no server-side image scaling. A `thumbnail`
therefore has the same URL and bytes as the original, and neither `original` nor
`thumbnail` includes `width`/`height`. Clients that require a resized bitmap must
scale it themselves. This is deliberate: adding a thumbnail pipeline would need
new storage, background workers and cache invalidation, which is out of scope for
a read-time derivation.

### CiteThisPage

`/special/cite-this-page/` is the `Special:CiteThisPage` equivalent. It accepts
`page` or `title`, plus the optional MediaWiki `id` as an oldid (a global revid or
a `p{page_id}-r{number}` slug). Without `id`, the page's current revision is
cited. The page renders three copyable snippets:

- **Plain text:** title, site name, retrieval date and permalink.
- **Wiki markup:** the same information with `[[Title]]` markup.
- **Permalink:** title, revision id, site name, retrieval date and the absolute
  `/r/{revid}` URL.

The site name comes from the existing `SiteConfig.site_name`; the retrieval date
is the server's local date. The view requires the global read right and the
page-level read policy. A missing, deleted, suppressed or otherwise unreadable
page renders the form with a clear message and HTTP 404 rather than exposing
content. Every value is auto-escaped by the template, which keeps a hostile site
name or title from becoming markup. The special index lists the page in its Tools
section. No new setting, model or permission is added.

## Consequences

- PageImages stays correct through edits, moves, aliases and deletions because it
  is recomputed from the current revision and live file records.
- Detail reads pay one parse and a bounded set of file lookups; list reads and
  history reads pay nothing. The REST list keeps its calibrated query budget.
- Citation output is always current: it uses the requested revision id and the
  configured site name, and it does not cache stale text.
- The thumbnail contract is intentionally weaker than MediaWiki's. The API docs
  state that `thumbnail` is the original and omit dimensions, so clients are not
  misled into expecting a smaller image.
- A page whose first file link is broken still gets no image; users must fix the
  link rather than rely on a fallback. This matches MediaWiki's "first valid
  image" behaviour and keeps selection deterministic.

## Rejected alternatives

- **Store `Page.page_image` or a projection row.** It would need updates on every
  edit, move, upload, delete and restore, and would drift from the parse facts.
- **Scan `FileUsageBinding` for the page.** The binding is unordered and does not
  preserve document order; the parser facts do.
- **Scale thumbnails in the request.** It would add CPU and memory pressure to
  read paths and require storing generated variants. A future ADR can add a
  thumbnail service behind the same `source` contract.
- **Use the `MediaWiki` namespace or a translation page for citation text.**
  Citation output is generated data, not interface copy; template auto-escaping
  and the three stable formats are enough.
- **A new `cite` permission.** Reading a page is already the correct gate; the
  citation contains no information beyond what the read path exposes.
