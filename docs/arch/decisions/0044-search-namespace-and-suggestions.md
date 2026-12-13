# ADR 0044: Search namespace filters and did-you-mean suggestions

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0014](0014-replaceable-components-and-language-neutrality.md)

## Context

Search-v1 fixes matching (case-insensitive substring over title, text and
serialized properties) but leaves ranking and every surrounding read feature to
the calling surface. Two gaps remained for MediaWiki parity:

- A search could not be narrowed to one namespace. The web UI had no namespace
  control, the REST endpoint accepted only `q`, and MediaWiki `list=search`
  silently ignored `srnamespace`.
- A misspelled query produced an empty result set. MediaWiki offers a
  "Did you mean" link built from close title matches; Djanki returned only the
  empty state and a create-page action.

Both features are read-path concerns. They must not change the search-v1 wire
contract, must keep the existing visibility rules (deleted and suppressed pages,
`MediaWiki` namespace, read permission), and must not add a dependency.

## Decision

### Namespace filtering above the contract

`search_documents(query=..., user=..., namespaces=[...])` accepts an optional
iterable of namespace ids. When supplied, it adds
`page__namespace__in=[...]` before the ranking `order_by`, so the filter can
never outrank or bypass a visibility predicate. `None` means every searchable
namespace; an empty iterable matches nothing. `apps.search.backends` keeps its
v1 `search()` signature and does not pass a filter, so the checked-in contract
fixture is unchanged.

A shared `_visible_documents()` helper in `apps.search.services.index` now holds
the permission check, `MediaWiki` exclusion and deleted/suppressed predicates.
Both search and suggestions use it, which keeps the two read paths aligned.

### Surfaces

- **REST:** `GET /api/v1/search/?q=...&namespace=0,4` parses comma-separated
  ids, rejects non-numeric and unregistered ids with a `400` validation error,
  and passes the resulting list to `search_documents`. The optional parameter is
  documented in the OpenAPI schema.
- **MediaWiki:** `list=search` accepts `srnamespace` as pipe- or comma-separated
  digits. `MediaWikiActionSerializer` validates every id against the namespace
  registry and stores a sorted, de-duplicated list; an unknown id is a `400`
  with a `srnamespace` field error. The filter is passed to `_search_list` on
  every request, including offset `srcontinue` requests, so a continuation
  cannot widen the namespace set.
- **Web UI:** `/search/` gains a namespace select populated from
  `namespaces_info()`. The chosen id is parsed from `?namespace=`, applied to
  the query, and encoded into the pager prefix with `q`, so page 2 keeps the
  filter. Unknown namespace values are ignored (the page stays readable)
  instead of producing a form error.

### Did-you-mean suggestions

`apps.search.services.index.search_suggestions(query, user, limit=5)` returns
`SearchSuggestion(page_id, title, namespace)` rows:

- Candidates come from two bounded queries over visible documents: titles whose
  first character matches the query's first character, and the most recently
  updated visible documents. Each query is sliced to
  `SUGGESTION_SCAN_LIMIT = 500`, so the whole table is never materialized.
- `difflib.get_close_matches` (standard library, no dependency) compares
  case-folded titles with `SUGGESTION_CUTOFF = 0.6`; the first original title
  per case-folded key is returned.
- The candidate queryset reuses `_visible_documents()`, so the global read
  check, `MediaWiki` exclusion and deleted/suppressed predicates hide
  unreadable pages before `difflib` sees a title.
- An empty query or `limit <= 0` returns `[]`; a caller without the site read
  right raises `PermissionDenied`, matching `search_documents`.

`GET /api/v1/search/suggestions/?q=...` returns
`{"query": ..., "suggestions": [{"title": ..., "url": ...}]}` with site-relative
page URLs (namespace prefix included). The web UI computes suggestions only when
the query matches fewer than three pages and renders them as links under the
results or empty state. Suggestions are a separate endpoint and are not part of
search-v1; the contract's query document therefore does not change.

### Ordering caveat

Namespace filtering does not alter the database backend's existing ranking:
title matches first, then newest updated, then page id. Suggestions are ordered
by `difflib` similarity, not by page recency. Neither ordering is fixed by
search-v1.

## Consequences

- Readers can narrow searches without learning MediaWiki's namespace ids: the
  form offers names, while REST and the action API accept ids.
- REST and MediaWiki callers get a clear validation error for unknown
  namespaces; the web form degrades gracefully.
- Suggestion cost is bounded by two capped 500-row queries and one global read
  check (there is no per-candidate permission lookup). On very large wikis the
  cap trades recall for predictable latency; a future relevance engine can
  replace the scan without a contract change.
- The search-v1 fixture and conformance suite still pass unchanged because the
  adapter's `search()` call omits `namespaces`.
- New interface string `Did you mean:` is registered in
  `apps/interface/contracts/messages.json` and translated in both Chinese
  catalogues.

## Rejected alternatives

- **Add `namespaces` to the search-v1 query document:** unnecessary for the
  replaceable indexer/query boundary, and it would force the Rust service and
  the conformance fixture to change for a Django read-path feature.
- **Load every title and run `difflib` over the full list:** unbounded memory and
  query cost on large wikis.
- **Use `LIKE` on `prefix` only:** misses a typo in the first character and gives
  no similarity ranking.
- **Reject unknown namespaces on the web form:** a hand-edited URL would turn
  into a 403/400 page instead of a readable, unfiltered result set; REST and
  MediaWiki remain strict for programmatic callers.
- **Put suggestions inside `SearchDocument`:** suggestions are derived, bounded
  and permission-sensitive at request time; persisting them would add a
  projection to rebuild for no benefit.
