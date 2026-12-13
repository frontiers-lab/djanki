# ADR 0073 — TemplateData-aware insertion and suggestion recall

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0044](0044-search-namespace-and-suggestions.md),
  [ADR 0047](0047-editor-and-media-viewer.md),
  [ADR 0052](0052-templatedata.md)

## Context

Two follow-ups were left open after the template and search work:

- The content editor's `{{T}}` toolbar button inserted a literal
  `{{Template}}`. TemplateData already stores machine-readable parameter
  metadata and is exposed at
  `GET /api/v1/templates/{lookup}/templatedata`, but insertion did not read it.
- Did-you-mean suggestions scanned 500 titles. The first-character scan was
  ordered by update time, exactly like the recent-titles window, so many newer
  pages could hide a correct but older title that still shared the query's first
  letter. Recall was bounded and not operator-tunable.

Both are presentation/read-path concerns. They must not add a dependency or a
migration, must keep the existing editor POST path and search-v1 contract
unchanged, and must preserve every visibility and permission rule.

## Decision

### TemplateData-aware insertion (browser)

`initEditor()` now routes the `{{T}}` button to a native `<dialog>` rendered by
`webui/edit.html` (closed and inert without JavaScript). The dialog exposes
data hooks rather than a client-side template:

- `data-templatedata-url` is `reverse("api-template-templatedata", lookup="__TITLE__")`;
  `djanki.js` substitutes the URL-encoded title.
- `data-suggest-url` is the existing opensearch endpoint; requests add
  `namespace=10` and `limit=8`.
- `data-template-name-input`, `data-template-suggestions`,
  `data-template-recent`, `data-template-params`, `data-template-status` and
  the cancel/insert buttons are the rendering hooks.

Flow:

1. Opening the dialog captures the textarea selection (so insertion still
   replaces it) and pre-fills a selected plain word as the template name.
2. Typing debounces for 250 ms, fills a `<datalist>` with Template-namespace
   titles from opensearch (the namespace prefix is stripped), and fetches the
   template's TemplateData.
3. Parameters render in `paramOrder` then remaining key order. Each field shows
   the label, a required marker, a type-appropriate input (`number`, `date`,
   `url`, a boolean checkbox or text), and hints for the description, aliases and
   default. A template with a block but no parameters shows the existing
   "No parameters are documented yet." hint.
4. Insert builds `{{Name|param=value|...}}` from non-empty fields, escapes a
   literal `|` as `{{!}}` and collapses newlines, replaces the captured
   selection through the shared `replaceRange()` path (native undo where
   available), remembers the name and closes the dialog.

The last eight names live in `localStorage` under `djanki.recentTemplates` and
render as focusable chips. All storage access is wrapped in `try/catch`, so a
private window simply loses the convenience.

Progressive degradation:

- A template without a block (404), an offline or failed fetch, or a missing
  fetch API clears the parameter list, shows "This template has no TemplateData
  yet." and still lets Insert build a plain `{{Name}}` call.
- A browser without `HTMLDialogElement.showModal()` falls back to the original
  `{{Template}}` selection wrap.
- With no JavaScript the dialog never opens and the ordinary form POST is
  unchanged.

The dialog uses the native focus trap, Escape handling and focus restoration.
Labels are associated with inputs and chips are real buttons, so the feature is
keyboard accessible without custom key handling.

### Suggestion recall

`search_suggestions()` keeps the same public signature and `difflib` matching
(`cutoff = 0.6`), but candidate generation is now two deliberately different
bounded scans:

1. a fallback **title-prefix scan** filtered to the query's first character and
   ordered by `(title, page_id)`, and
2. the **recent-titles window** ordered by `(-updated_at, page_id)`.

The title-ordered scan is the recall fix: an older title sharing the first
letter can no longer be pushed out by newer pages, which is what the previous
update-time-ordered prefix query and the recent window both did. Results remain
case-folded, first title wins, and at most `limit` suggestions (default 5) are
returned.

`settings.DJANKI_SEARCH_SUGGEST_SCAN_LIMIT` (environment variable of the same
name) caps each scan and defaults to **2000** (was a hard-coded 500). The
service reads it at call time through `_suggestion_scan_limit()`, which ignores
non-integers and non-positive values (falling back to 2000) and clamps to a
100000-row safety ceiling.

## Query cost

One suggestion call executes exactly **two SQL queries**:

| Query | Predicate | Order | Cap |
| --- | --- | --- | --- |
| fallback prefix | visible rows with `title__istartswith = query[:1]` | `title, page_id` | `scan_limit` |
| recent window | visible rows | `-updated_at, page_id` | `scan_limit` |

Both reuse `_visible_documents()`, so the single `core.read` check, the
`MediaWiki` exclusion and the deleted/suppressed predicates run before any title
is read, and there is no per-candidate permission or namespace query. The
candidate set is bounded by `2 × scan_limit` titles and matching runs in memory.
Raising the limit increases recall and linearly increases rows read/transferred;
it does not change the two-query shape. `tests/test_performance.py` is unchanged;
the new suggestion budget test asserts the constant two-query cost.

## Consequences

- Editors get a documented insertion form without touching wikitext syntax
  manually, while every write still goes through the ordinary editor POST and
  the existing `base_revid`/permission rules. Insertion only edits the textarea.
- The server remains the source of truth: TemplateData parsing/validation stays
  in `apps.template.services.templatedata`, and the client consumes the
  validated JSON.
- Suggestion recall is operator-tunable without a code change, and the constant
  two-query cost is documented and regression-tested.
- New `{% ui %}` keys were deliberately avoided so the interface-message
  registry and translation catalogues do not change; the dialog reuses existing
  keys and keeps two small English labels in the template.
- The search-v1 contract and the Rust search service are untouched: suggestions
  remain a Django read-path feature outside the versioned contract.

## Rejected alternatives

- **Add a client framework or a rich-text editor:** violates the
  dependency-free, server-rendered-first constraint and creates a second editing
  surface.
- **Render a template form server-side:** would need a request per keystroke or
  a page reload and would still require the same fetch path; the native dialog
  is smaller and degrades cleanly.
- **Store recent templates server-side:** a personal convenience with no
  cross-device requirement and no new table; `localStorage` with failure
  tolerance is enough.
- **Scan every visible title:** unbounded memory and row transfer on large
  wikis.
- **Only raise the 500-row cap:** keeps the recency-ordered prefix query, so the
  same older titles stay hidden; reordering the fallback scan is the actual
  recall fix.
- **Add `namespaces` or a suggestion field to search-v1:** suggestions are
  derived and permission-sensitive at request time; the contract does not need
  to change.

## Tests

```bash
uv run pytest apps/search/tests.py apps/webui/test_editor_and_media.py -q
```

Coverage includes the dialog hooks and fetch URLs in the rendered editor, the
static asset hooks, graceful fallback markers, the configurable scan limit, the
recall regression for a title outside the recency window, permission and hidden
page exclusion, and the two-query budget.
