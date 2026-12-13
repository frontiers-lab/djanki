# ADR 0043 — Nuke-style mass deletion

- **Status:** Accepted
- **Date:** 2026-12-13
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0029](0029-block-parity.md), [ADR 0035](0035-partial-blocks.md)

## Context

Djanki can delete one page at a time from the page API and the browser, but a
moderator cleaning up a spam run, an import batch or a misnamed page family has
to repeat that action for every title. MediaWiki's Nuke extension solves this by
listing pages whose title starts with a supplied prefix, showing an editable
selection, and deleting the chosen pages with the ordinary delete right.

Djanki titles are not a stored column. The `properties` slot holds the primary
title and aliases, and `TitleBinding` projects them with a case-folded
`normalized_title` key while `released_at IS NULL`. Any bulk matcher must use
that projection so it sees exactly the pages the read path resolves, and it must
reuse `delete_page()` so soft deletion, projection release, hooks, the
operation log and permission checks stay in one place.

## Decision

### Matching semantics

- The pattern is a **case-insensitive prefix**, not a regular expression.
  Prefix matching is what MediaWiki Nuke offers, is cheap to reason about for an
  administrator, and cannot accidentally match unrelated titles through a
  poorly escaped regex.
- Normalization mirrors `apps.core.titles.normalize_title()` where it affects
  matching: NFC, underscores folded to spaces, whitespace runs collapsed, then
  `casefold()`. The result is compared with
  `TitleBinding.normalized_title__startswith` in the selected namespace.
- Only **active primary** bindings match (`is_primary=True`,
  `released_at IS NULL`). A deleted page has already released its bindings, so it
  never appears; aliases never widen the match.
- Results are ordered by `-page_id` (newest page first), matching Nuke's "newest
  first" default. The limit defaults to 100 and is clamped to 1–500; one extra
  row is fetched to report whether more matches exist without a second count
  query.

### Skip rules

`nuke_preview()` requires `core.delete_page` immediately, then marks each match
deletable or skipped with a machine-readable reason:

| Reason | Meaning |
| --- | --- |
| `deleted` | The page is already soft-deleted |
| `suppressed` | `Page.is_suppressed` or the current revision is suppressed |
| `no_revision` | The page has no current revision to use as `base_revid` |
| `protected` | The effective edit protection (including cascaded levels) exceeds the performer's group |
| `permission` | `can(user, "delete", page)` fails: delete protection, `MediaWiki` namespace without `core.edit_interface`, or a partial block |

A preview returns skipped rows so the UI can explain why a page will not be
removed. `nuke_delete()` reports those rows as failures/skips and never attempts
them.

### Per-page transactions and logging

`nuke_delete()` re-runs the preview and calls `delete_page()` for each selected
page with the page's **current revision id** as `base_revid`. `delete_page()` is
already atomic; wrapping each call in the service's own iteration means a stale
`base_revid`, a newly applied protection, a newly denied permission or a hook
veto raises an ordinary domain error for that page. The service records the
failure and continues, so successful deletions before and after it stay
committed. Unexpected exceptions are not swallowed.

Every page therefore keeps its ordinary `page.deleted` operation-log row,
including the actor, reason and revision id. After a run that deleted at least
one page the service also emits one `page.nuked` operation-log summary with the
namespace, pattern, matched count, deleted count and failed count. The summary
deliberately omits titles and page ids: delete rows are already hidden from
callers without the deleted-content right, and a batch row must not become a
side channel for the same information.

### Surfaces

- **Service:** `apps/core/services/nuke.py` exposes `nuke_preview()` and
  `nuke_delete()`. The delete function accepts an optional `page_ids` collection
  so a caller can act on a selection; omitting it selects every previewed page.
- **Browser:** `/special/nuke/` renders the GET preview form, a preview table
  with checkboxes and skip reasons, and a CSRF-protected POST that deletes the
  selected rows or every deletable match. The special index links it from the
  Tools section only for callers with `core.delete_page`.
- **REST:** `POST /api/v1/pages/nuke/` defaults to `dry_run=true` and returns the
  matched pages with `deletable` and `skip_reason`. `dry_run=false` deletes the
  selection named by `page_ids` (an empty list deletes nothing; an omitted list
  deletes every deletable match) and returns per-page `deleted`/`reason`.

No model, migration or permission is added. `core.delete_page` already means
"may delete pages", and the existing `delete_page()` service remains the only
write path.

## Consequences

- A moderator can inspect the full match set before deleting anything, and the
  strong per-page checks mean a bulk operation cannot bypass protection,
  suppression, blocks or the interface-namespace right.
- Partial failure is visible: the operator sees which pages were deleted and
  why the rest were not, and no compensating transaction is required.
- The batch cannot atomically cover more than one page. That is intentional:
  holding locks on hundreds of pages in one transaction would block editing for
  the duration of the run, and a hook veto on page 400 should not undo pages
  1–399.
- Matching is cheap (one indexed range scan on `(namespace, normalized_title,
  released_at)`), but the per-page permission check still evaluates active
  blocks and cascaded protection for each candidate. The 500-row cap bounds the
  cost of a preview or run.
- The prefix is not anchored to a word boundary. `Foo` matches `Foobar`; that is
  the MediaWiki behaviour and is documented in the form.

## Rejected alternatives

- **Regular-expression patterns.** More powerful, but every administrator would
  need to reason about escaping and catastrophic backtracking, and Nuke's
  established contract is a prefix.
- **A single transaction for the whole batch.** It would make one failure abort
  every page and hold row locks for the entire run. Per-page transactions plus a
  per-page result table give a better audit trail.
- **A new `core.nuke` permission.** It would duplicate the meaning of
  `core.delete_page` and create a second permission to seed, test and explain.
  The per-page `can(..., "delete")` check is the correct gate.
- **Storing the batch in a new model.** The operation log already records every
  per-page delete and can carry a summary row; a batch table would be another
  source of truth to keep consistent.
- **Revealing page titles in the `page.nuked` summary.** It would leak deleted
  content to readers who can see the unified log but not the delete log.
