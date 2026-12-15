# Search Contract v1

Status: current. Contract name `search`, version `1`.

[ADR 0014](../arch/decisions/0014-replaceable-components-and-language-neutrality.md)
splits search into an indexer and a query service. This document is the
implementation-neutral contract for both. The database `SearchDocument`
projection and the future Rust/tantivy service are two implementations.

## Service endpoint

The first adapter is `GET /internal/v1/search`:

```bash
curl -G http://127.0.0.1:8000/internal/v1/search \
  -H "X-Djanki-Internal-Token: $DJANKI_INTERNAL_TOKEN" \
  --data-urlencode 'q=lighthouse' --data 'limit=20' --data 'offset=0'
```

- The shared token comes from `DJANKI_INTERNAL_TOKEN`; an unset token returns `404`,
  a missing or wrong token returns `403` in the standard error envelope.
- `q` is required; `limit` (1–100, default 20) and `offset` (default 0) are optional.
- `user=<username>` runs the query as that user and enforces their read right. When
  it is omitted the caller is anonymous and `SiteConfig.anonymous_read` applies.
  Unknown usernames are a `400` validation error, never a silent anonymous fallback.
- Successful responses carry `X-Djanki-Contract: search/1`.
- The route is excluded from the public OpenAPI document; deployments must also keep
  `/internal/` out of the public ingress.

Two implementations satisfy this contract:

- the Django route above, backed by the database projection;
- the Rust service in `services/search` (append-only log persistence replayed on
  startup), which passes
  `apps/search/contracts/search-v1.json` under `cargo test` and serves
  `GET /internal/v1/search` plus index maintenance routes
  (`POST /internal/v1/index`, `DELETE /internal/v1/index/{page_id}`,
  `POST /internal/v1/index/reset`).

Set `DJANKI_SEARCH_SERVICE_URL` to make the Django internal endpoint query the Rust
service. The outbox sink `apps.search.services.remote.push_event` keeps the index in
step, and `push_search_index` performs a full rebuild.

## Index document

An indexer receives one document per current page revision:

```json
{
  "title": "Coast",
  "text": "A lighthouse stands by the coast.",
  "properties": {"infobox": {"climate": "Temperate"}}
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `title` | `string` | Primary page title. |
| `text` | `string` | Canonical main-slot text. |
| `properties` | `object` | Additional searchable properties (infobox and similar), serialized with sorted keys for matching. |

The indexer assigns each document a stable page id (`page_id`) and records the
source `revision_id`; the query response returns both. Indexing the same page
again replaces its previous document.

## Query

```json
{"query": "lighthouse", "limit": 20, "offset": 0}
```

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `query` | `string` | required | Case-insensitive substring to match. An empty or whitespace-only query returns no results. |
| `limit` | `integer` | `20` | Maximum hits to return. Implementations clamp to `100`. |
| `offset` | `integer` | `0` | Number of leading hits to skip. |

## Response

```json
{
  "results": [
    {"page_id": 1, "revision_id": 10, "title": "Coast", "snippet": "…lighthouse stands…"}
  ]
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `page_id` | `integer` | Stable page identifier. |
| `revision_id` | `integer` | Revision that supplied the indexed content. |
| `title` | `string` | Primary title. |
| `snippet` | `string` | Non-empty plain-text excerpt; contains the query (case-insensitively) when the match is in indexed content. |

### Semantics fixed by v1

- Matching is a case-insensitive substring match over title, text and serialized
  properties.
- Deleted and suppressed pages are never returned.
- Read permission is enforced by the calling service; backends do not authorize.
- Each `page_id` appears at most once per response.
- `limit`/`offset` are honoured.

### Not fixed by v1

Result ordering is deliberately unspecified: v1 allows the current title-first,
newest-first ranking or a future relevance engine without a contract change.
Consumers must not depend on order. Changing the matching mode or
a field's meaning requires a new contract version.

### Outside the contract

Namespace filtering and did-you-mean suggestions are read-path features layered
above this contract:

- The Django REST, web UI and MediaWiki surfaces accept a namespace filter.
  The database path applies it in `search_documents(..., namespaces=[...])`
  before ranking; the Rust service accepts the additive `namespace=0,10`
  query parameter (absence searches all namespaces, an empty value matches
  nothing) and returns each hit's `namespace`. Django re-applies the filter
  against the database, so an older service that ignores the parameter
  still cannot return out-of-namespace hits. The conformance fixture is
  unchanged.
- Snippets are plain text on both paths: Markdown/wikitext markup (heading
  marks, wiki/Markdown links, table pipes, emphasis) is stripped before
  excerpting, matching the database path's `plain_snippet_text`.
- `GET /api/v1/search/suggestions/?q=...` is a separate Django endpoint that
  derives bounded `difflib` candidates from visible titles. It is not part of
  search-v1 and an alternative indexer does not need to implement it.

See [ADR 0044](../arch/decisions/0044-search-namespace-and-suggestions.md).

## Conformance suite

The canonical corpus and query cases are checked in at
[`apps/search/contracts/search-v1.json`](../../apps/search/contracts/search-v1.json).
The JSON declares the contract name and version, a `corpus` of documents and
`cases` of queries with `expected_keys`, optional `max_results`, optional
`snippet_contains_query`, and optional `limit`/`offset`.

Python implementations implement `apps.search.conformance.SearchBackend`:

```python
class SearchBackend(Protocol):
    def reset(self) -> None: ...
    def index(self, document: IndexDocument) -> int: ...
    def search(self, query: str, *, limit: int = 20, offset: int = 0) -> list[SearchHit]: ...
```

`check_search_conformance(backend)` indexes the corpus and returns failure lines
(empty means pass); `assert_search_conformance(backend)` raises on failure. Tests
run the suite against:

- `apps.search.backends.DatabaseSearchBackend`, the reference implementation;
- `InMemorySearchBackend`, an independent implementation proving engine neutrality;
- `EmptySearchBackend`, which must fail, proving the suite is not vacuous.

Run:

```bash
uv run pytest apps/search/tests.py -q
```

## Versioning rules

The rules in [parse-v1](parse-v1.md#versioning-rules) apply unchanged: additive
fields are backward compatible, removing or re-typing a field requires a new
fixture and page, and every implementation must pass the checked-in suite in CI.
