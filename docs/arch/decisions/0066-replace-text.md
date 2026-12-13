# ADR 0066 — ReplaceText-style bulk text replacement

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0029](0029-block-parity.md), [ADR 0030](0030-typed-hook-completion.md),
  [ADR 0043](0043-nuke-mass-deletion.md)

## Context

MediaWiki's ReplaceText extension lets an administrator find text in page bodies
(literally or with a regular expression), preview the matching pages, and replace
every occurrence with an edit summary. Djanki already has direct-title export and
Nuke-style bulk deletion, but no way to make the same small correction across a
family of pages. Doing it by hand means opening, editing and saving each page and
losing the guarantee that the page did not change between reading and writing.

Djanki page text is the immutable `main` slot of the current revision. A bulk
writer must therefore read the current revision, produce a new main text, and call
the ordinary edit service with that revision id as `base_revid`. Any other path
would bypass protection, blocks, blacklists, hooks, change tags, projections and
the operation log.

## Decision

### Matching semantics

- The scan reads the current revision's `main` slot for every live page
  (`is_deleted=False`, `is_suppressed=False`, current revision present and not
  suppressed). It does not read the search projection: the projection is a
  rebuildable cache for search and is not a correctness source for writes.
- **Literal mode** compiles `re.escape(search)` and inserts the replacement
  verbatim. A replacement containing `\1` keeps the backslash; the literal text is
  never interpreted as a template.
- **Regex mode** compiles the search as a Python regular expression and treats the
  replacement as a Python replacement template (`\1`, `\g<name>`). This matches the
  MediaWiki extension's "use regular expressions" contract.
- Matching is **case-insensitive by default** and becomes exact when the caller
  checks "Match case". The same pattern is used for counting and rewriting.
- An optional **namespace** filter restricts the scan to one registered namespace.
  An optional **category** filter uses active `CategoryBinding` rows
  (`released_at IS NULL`) with the case-folded category key, so only current
  members match.
- Results are ordered by page id, the total number of occurrences is reported, and
  the first match on each page is shown with 80 characters of context on each side.

### Bounds

The scan is deliberately finite. One run inspects at most **500** pages (default
100), accepts a search of at most **500** characters and a replacement of at most
**1,000** characters, and **refuses to rewrite a page with more than 1,000
matches**. A page above that match ceiling is returned with
`skip_reason="too_many_matches"` and is never written; the operator must narrow the
search instead of receiving a silently partial rewrite. Pages are inspected in
primary-key order, and `truncated` reports when the page limit stopped the scan
before the last candidate.

These limits bound the cost of a preview and prevent a short pattern such as a
single space from holding row locks or producing an enormous revision.

### Permission and skip rules

`preview_text()` and `apply_replacements()` first require the global
`core.edit_page` right. Each matched page is then evaluated with
`can(user, "edit", page)` and `can_reuse_current_content(user, page)`; a page the
performer may not edit (edit protection above their group, a partial or sitewide
block, the MediaWiki namespace without `core.edit_interface`, or a suppressed
current revision) is returned with `replaceable=False` and
`skip_reason="permission"`. Skip reasons are:

| Reason | Meaning |
| --- | --- |
| `permission` | The performer may not edit this page |
| `too_many_matches` | More than 1,000 occurrences on the page |
| `no_match` | The text no longer matches when the replacement is applied |
| `no_revision` | The page lost its current revision or main slot |

The prepare step never writes. The apply step calls `edit_page()` again for every
page, so protection, blocks, blacklists, title/interface rules, hooks and tag
validation are enforced a second time by the single write path.

### Per-page transactions and conflicts

`apply_replacements()` reloads each previewed page and passes the **previewed
revision id** as `base_revid`. If another editor saved in between, the page's
current revision no longer matches and the service reports `edit_conflict` for that
page without touching it. Every write keeps its own transaction, so an expected
domain failure on one page (stale revision, newly applied protection, hook veto,
invalid tag) is recorded as a failed outcome and the remaining pages still commit.
Unexpected exceptions are not swallowed.

Each successful page produces an ordinary `page.edited` operation-log row and a
normal revision with the supplied summary, optional minor flag and change tags.
No separate batch table or summary event is introduced.

### Surfaces

- **Service:** `apps/core/services/replace_text.py` exposes `preview_text()`,
  `apply_replacements()` and the `replace_text()` convenience wrapper.
  `apply_replacements()` accepts an optional `page_ids` collection so a caller can
  act on a selection rather than every previewed page.
- **Browser:** `/special/replace-text/` is a CSRF-protected POST form
  (search, replacement, namespace, category, regex, match case, minor, summary,
  tags, page limit). "Preview only (dry run)" is checked by default and writes
  nothing; unchecking it applies the replacement. The page renders a preview table
  (title, namespace, match count, context, readiness) or a per-page result table
  (updated/skipped/failed, revision id, details). The special index lists it in the
  Tools section for callers holding `core.edit_page`.
- **REST:** intentionally UI-only in this iteration. The service is already the
  single write path, so an endpoint can be added later without changing semantics;
  no serializer, schema or MediaWiki adapter surface is introduced now.

No model, migration, permission or dependency is added. `core.edit_page` already
means "may edit pages", and `edit_page()` remains the only write path.

## Consequences

- An administrator can inspect every match and its context before writing, then
  apply the change as ordinary revisions with a consistent summary and tag.
- A page that the operator cannot edit, or that changed after the preview, is
  visible as a skip/failure instead of being overwritten. Successful pages are not
  rolled back because another page failed.
- The scan is linear in the number of inspected pages, plus one slot prefetch and
  one permission evaluation per page. The 500-page and 1,000-match ceilings bound
  a run; a wiki larger than the ceiling is handled by narrowing namespace/category
  or by raising the limit up to the hard maximum.
- Because matching uses Python's `re`, a pathological regular expression can still
  be expensive. Patterns are trusted operator input, like the title and spam
  blacklists; the page and match ceilings bound the work per page but are not a
  regex timeout.
- A page with more than 1,000 occurrences must be edited manually or with a more
  specific search. That is safer than silently replacing only the first N.

## Rejected alternatives

- **Scanning `SearchDocument`.** The search projection excludes the MediaWiki
  namespace and can be stale after a rebuild failure; using it as the write source
  would make replacements depend on search-index health and would miss pages.
- **One transaction for the whole batch.** It would hold locks across hundreds of
  pages and make one hook veto undo otherwise valid edits. Per-page transactions
  plus a per-page result table give a better audit trail.
- **Capping matches and replacing the first N.** A partial rewrite is invisible in
  the result and hard to reason about. Refusing the page is explicit.
- **A new `core.replace_text` permission.** It would duplicate `core.edit_page`
  and create another seeded permission. Per-page `can(..., "edit")` is the correct
  gate.
- **A REST endpoint now.** The browser and service cover the feature, and a REST
  surface would add serializer, schema and compatibility commitments without a
  distinct consumer. The named service functions keep that option open.
