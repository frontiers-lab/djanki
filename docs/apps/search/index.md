# Search App

`apps.search` maintains a rebuildable `SearchDocument` for each page's current
revision. `SearchConfig.ready()` registers synchronization in the core projection
registry; title, main text and serialized properties are indexed transactionally.
The initial backend is portable database `icontains` matching with title-first
metadata and plain-text excerpts, not an external search engine or FTS ranking.

## Interfaces

- `GET /api/v1/search/?q=...` returns paginated page ids, titles, revision ids and
  snippets.
- `GET /api/v1/search/?q=...&namespace=0,4` limits hits to comma-separated
  namespace ids; non-numeric or unregistered ids are a `400` validation error.
  `GET /api/v1/search/suggestions/?q=...` returns up to five close titles with
  site-relative page URLs for a did-you-mean link.
- `GET /api/v1/search/opensearch/?q=...` returns MediaWiki's positional
  `[query, titles, descriptions, urls]` array; `namespace` is optional and
  `limit` defaults to 10 with a maximum of 20. MediaWiki clients use
  `action=opensearch` with the same parameters instead.
- Search requires `core.read` and omits deleted/suppressed pages from results;
  indexed rows are retained for rebuild consistency.
- The web UI at `/search/` offers a namespace select and preserves the filter in
  pagination links; when a query has fewer than three matches it shows the
  did-you-mean titles.
- Run `uv run python manage.py rebuild_search_index` to reconstruct the index, or
  pass `--check` to report drift without writing.
- Search uses current revisions only; historical content and file metadata are not
  included.

## Highlighting

`apps.search.services.highlight.highlight(text, query)` returns safe HTML for a
search hit: the source text is escaped first, then case-insensitive matches for
each whitespace-split query token are wrapped in `<mark>`. Terms shorter than
two characters, common English stopwords, duplicate tokens and tokens beyond
the count/length caps (`HIGHLIGHT_MAX_TERMS = 8`,
`HIGHLIGHT_MAX_TERM_LENGTH = 64`) are ignored. Content can never introduce tags
or attributes, so the result is safe to render with `|safe`; the only markup the
helper adds is `<mark>`.

The web UI highlights both the result title and the excerpt. REST search keeps
its raw `snippet` and adds an additive `snippet_html` field with the same
escaping and marking. MediaWiki `list=search` keeps its plain snippet because
that shape is consumed by MediaWiki clients. See
[ADR 0050](../../arch/decisions/0050-search-highlighting-and-opensearch.md).

## OpenSearch

`search_opensearch(query=..., user=..., limit=10, namespaces=None)` returns
`OpenSearchHit(page_id, title, namespace, description)` rows for the MediaWiki
`action=opensearch` and REST opensearch endpoints. Matching is a
case-insensitive substring over the visible index's active primary titles
(prefix or interior match), prefix matches rank first and the rest follow title
order. Rows are de-duplicated by `(namespace, case-folded title)`; the query
uses the same read, deleted, suppressed and `MediaWiki`-namespace predicates as
`search_documents`. A description is a plain-text body excerpt only when the
query occurs in the body; title-only matches get an empty description. An
omitted namespace means every searchable namespace. Callers build full titles
with the registry prefix and site-relative page URLs.

## Namespace filtering and suggestions

`search_documents(query=..., user=..., namespaces=[...])` applies the namespace
filter before ranking and through the same visibility predicates as an
unfiltered search. `None` means all searchable namespaces; an empty iterable
matches nothing.

`search_suggestions(query, user, limit=5)` runs `difflib.get_close_matches` over
case-folded visible titles. Candidates come from two bounded scans:

- a **fallback title-prefix scan** over titles beginning with the query's first
  character, ordered by title (not by update time), so a correct title is not
  crowded out by newer pages;
- a **recent-titles window** ordered by update time, for the common case where
  the misspelled page was edited recently.

Each scan reads at most `settings.DJANKI_SEARCH_SUGGEST_SCAN_LIMIT` rows
(`DJANKI_SEARCH_SUGGEST_SCAN_LIMIT`, default 2000); the service reads the setting
at call time and clamps invalid values to the built-in default and a 100000-row
safety ceiling. A call therefore costs at most **two SQL queries and
`2 × scan_limit` candidate rows** and returns at most `limit` suggestions. There
is no per-candidate permission lookup and the whole table is never materialized;
raising the limit trades linear row transfer for recall on very large wikis.
The candidate queryset uses the same read and visibility predicates as
`search_documents`, so hidden and unreadable pages are excluded.
An empty query returns no suggestions; a caller without `core.read` raises
`PermissionDenied`. See
[ADR 0044](../../arch/decisions/0044-search-namespace-and-suggestions.md) and
[ADR 0073](../../arch/decisions/0073-template-insertion-and-suggestion-recall.md).

## Contract and conformance

The versioned, engine-neutral contract is [search-v1](../../contracts/search-v1.md).
Its canonical corpus and query cases are `apps/search/contracts/search-v1.json`;
the Python adapter is `apps.search.conformance` and the reference backend is
`apps.search.backends.DatabaseSearchBackend`. The tests run the suite against the
database backend, an independent in-memory backend and a deliberately broken
backend, so the suite cannot pass vacuously. Result ordering is not part of v1:
switching from update-time order to relevance ranking does not change the contract.

## Rust service and indexing

[ADR 0014](../../arch/decisions/0014-replaceable-components-and-language-neutrality.md)
makes search replaceable. Two implementations satisfy search-v1:

- **Rust service** — `services/search` (append-only event-log persistence replayed on startup).
  `cargo test` runs the checked-in search-v1 fixture. It serves
  `GET /internal/v1/search`, plus `POST /internal/v1/index`,
  `DELETE /internal/v1/index/{page_id}` and `POST /internal/v1/index/reset` on
  `DJANKI_SEARCH_BIND` (default `127.0.0.1:8788`), gated by
  `DJANKI_INTERNAL_TOKEN`. Set `DJANKI_SEARCH_INDEX_PATH` to persist the index as
  an append-only JSONL log replayed at startup; without it the index is in memory.
- **Database projection** — `SearchDocument` with `icontains` matching, the default
  query path and the fallback when the Rust service is unconfigured or fails.

Both implementations exclude the `MediaWiki` namespace (interface configuration is
not content) and a suppressed current revision. The projection deletes the row, and
the remote indexer plus its database revalidation refuse to index or return one.

Django switches the user search paths (REST `GET /api/v1/search/`, the web UI
`/search/`, MediaWiki `list=search`) and the internal search endpoint to the
Rust service when `DJANKI_SEARCH_SERVICE_URL` is set **and**
`DJANKI_OUTBOX_SINK` points at `apps.search.services.remote.push_event`;
otherwise they stay on the database path (fail closed), and a service failure
falls back to the database projection instead of erroring
(`remote_search_documents()` returns `None` for "use the database"). Remote
hits are re-checked against the database visibility rules and the namespace
filter before they are returned, so a stale index cannot leak deleted,
suppressed or out-of-namespace pages; row metadata comes from the database and
the remote snippet is cleaned to plain text. REST/web-UI remote results are
the contract's top 100 hits, paginated in memory. Index documents carry the
page `namespace` (the Rust service filters on the additive `namespace=0,10`
parameter) and code-model pages contribute their title only, matching the
database projection; Rust snippets strip markup like `plain_snippet_text`. The client opens internal URLs through `common.utils.internal_urlopen`,
which bypasses system and environment HTTP proxies so the internal token is never
forwarded to an ambient proxy. Index maintenance is driven by the outbox:

```bash
# keep the Rust index in step with revision/page events
DJANKI_OUTBOX_SINK=apps.search.services.remote.push_event \
DJANKI_SEARCH_SERVICE_URL=http://127.0.0.1:8788 \
DJANKI_INTERNAL_TOKEN=... \
uv run python manage.py relay_outbox

# full rebuild after a restart (the index is in memory)
DJANKI_SEARCH_SERVICE_URL=http://127.0.0.1:8788 \
DJANKI_INTERNAL_TOKEN=... \
uv run python manage.py push_search_index
```

The sink upserts the current document on `revision.created/deleted/restored` and
`page.restored`, and removes it on `page.deleted`. Documents are only indexed when the page is live and not page-suppressed and its
current revision is not suppressed. Full rebuilds reset the index and push every
visible current page.

## Limitations

The Rust index persists through `DJANKI_SEARCH_INDEX_PATH` (append-only JSONL,
replayed at startup); if that variable is unset, a restart requires
`push_search_index`. Logs written before namespaces were indexed replay those
documents as main-namespace until the next `push_search_index`. Relevance
ranking (tantivy/OpenSearch) remains.
The database path ranks title matches first, then update time; the Rust index ranks
title matches first, then page id. Order is not fixed by search-v1.
