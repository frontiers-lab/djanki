# ADR 0050: Search result highlighting and `action=opensearch`

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0044](0044-search-namespace-and-suggestions.md)

## Context

Search-v1 fixes matching and leaves presentation to each read surface. Two
MediaWiki parity gaps remained:

- Search results returned plain text. Readers could not see which part of a
  title or excerpt matched, and a naive fix would either render untrusted page
  content as HTML or mark up substrings without escaping them.
- Search boxes could not call MediaWiki's lightweight `action=opensearch`
  endpoint, which returns a positional array of titles, descriptions and URLs
  for type-ahead suggestions.

Both are read-path features. They must not change the search-v1 wire contract,
must keep the existing read and visibility rules (permission, deleted pages,
suppressed revisions, the `MediaWiki` namespace), and must not add a dependency
or a migration.

## Decision

### Safe highlighting helper

`apps.search.services.highlight` owns term extraction and markup:

- `highlight_terms(query)` splits on whitespace, strips surrounding ASCII
  punctuation and keeps case-insensitive unique tokens. It ignores tokens
  shorter than two characters and a small set of English stopwords, and caps
  the term count (`HIGHLIGHT_MAX_TERMS = 8`) and individual term length
  (`HIGHLIGHT_MAX_TERM_LENGTH = 64`).
- `highlight(text, query)` escapes the whole source text with
  `django.utils.html.escape` and wraps case-insensitive matches in `<mark>`.
  Matches are found on the raw text so the original spelling and case survive;
  every emitted text segment is escaped before it reaches the output. The
  helper is the only place that adds markup, and it adds nothing but `<mark>`.

Because escaping happens inside the helper, templates apply `|safe` only to the
helper's return value. Content such as `<script>`, quotes or a literal `<mark>`
is rendered as text, never as markup.

### Surfaces

- **Web UI:** `/search/` passes the result title and excerpt through
  `highlight()` and renders `title_html`/`snippet_html` with `|safe`.
  `djanki.css` styles `mark` with the theme's attention wash and normal ink,
  which keeps contrast in the light and dark palettes.
- **REST:** `GET /api/v1/search/` keeps its plain `snippet` and adds an additive
  `snippet_html` field using the same helper. Existing clients are unaffected
  and the search-v1 contract document does not change.
- **MediaWiki `list=search`:** its snippet stays plain text because that module's
  response shape is consumed by MediaWiki clients.

### OpenSearch

`apps.search.services.index.search_opensearch(query=..., user=..., limit=10,
namespaces=None)` returns `OpenSearchHit(page_id, title, namespace,
description)` rows:

- Matching is a case-insensitive substring over the visible index's active
  primary titles, so both prefix and interior matches are accepted.
- Prefix matches rank first; remaining rows follow title order with page id as
  the final tie-break, giving a stable order independent of update time.
- Rows are de-duplicated by `(namespace, case-folded title)` and capped at
  `limit`. The service reuses `_visible_documents()`, so the read check,
  `MediaWiki` exclusion and deleted/suppressed predicates apply before
  matching.
- A description is a plain-text excerpt only when the query occurs in the body;
  a title-only match gets an empty description.
- The optional namespace filter is applied before matching and never relaxes
  visibility. `None` means every searchable namespace.

Two endpoints expose it:

- **MediaWiki:** `action=opensearch` is GET-only. `search` is required, `limit`
  defaults to 10 and accepts at most 20, and `namespace` is optional. The
  response is the bare positional array `[query, [titles], [descriptions],
  [urls]]` with full titles and site-relative page URLs. Missing search terms,
  unknown namespaces and out-of-range or non-numeric limits are `400` field
  errors; a POST is rejected.
- **REST:** `GET /api/v1/search/opensearch/?q=...` accepts the same parameters
  and returns the same array, so a browser search box can use either surface.

## Consequences

- Highlighting is centralized, testable and independent of the rendering
  engine. No content HTML is ever injected; the only markup the helper adds is
  `<mark>`.
- The raw REST `snippet` stays stable for existing consumers, while
  `snippet_html` is documented as additive.
- Opensearch is title-oriented, matching MediaWiki's behavior: body text is not
  searched for a hit, but a body excerpt is returned as the description when the
  title also matches. Full-text search remains `list=search` and
  `/api/v1/search/`.
- Unknown namespaces and limits fail explicitly for programmatic callers. The
  web UI is unaffected because it does not call opensearch.
- No migration, dependency or contract fixture changes are required. Ordering is
  not fixed by search-v1.

## Rejected alternatives

- **Mark matches with string replacement before escaping:** untrusted content
  could inject tags, and escaping after insertion would either break the
  `<mark>` tags or leave content unsafe.
- **Return `mark_safe` from the helper unconditionally:** callers could pass
  already-unsafe content; the helper's contract is that it escapes, and
  templates still opt in with `|safe`.
- **Highlight every token:** single characters and stopwords would mark most
  results and add noise; the caps keep output bounded.
- **Make opensearch search body text too:** MediaWiki's endpoint is a title
  lookup for search boxes; full-text matching already has dedicated surfaces.
- **Add opensearch fields to search-v1:** the contract describes the indexer and
  query boundary; opensearch is a Django read-path response shape.
