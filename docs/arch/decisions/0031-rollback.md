# 0031 — MediaWiki-style rollback

- Status: Accepted
- Date: 2026-12-13
- Builds on: [ADR 0026](0026-change-tags.md), [ADR 0030](0030-typed-hook-completion.md)

## Context

Editors and anti-vandalism tools need a one-click way to undo the most recent
run of edits by a single account. MediaWiki's `action=rollback` does not take a
target revision: it reverts every consecutive edit by the named user starting at
the current revision and leaves the page in the state immediately before that
run. The feature belongs to the same moderation surface as patrol, delete and
protect, and it must be visible through the REST API, the MediaWiki adapter and
the browser UI.

The change-tag work (ADR 0026) already reserved the `rollback` tag, and the typed
hook work (ADR 0030) already declared the `rollback.perform` action, so rollback
only needed the service, transport endpoints and UI.

## Decision

1. **Service.** `apps/core/services/rollback.py::rollback_page()` takes a page,
   performer, target account and mandatory `base_revid`. It requires
   `core.rollback` plus the normal `edit` checks (authentication, block, namespace,
   deletion and edit protection), then walks backwards from the current revision
   over the target's consecutive edits. The new revision restores the `main`,
   `properties` and any additional slots of the revision immediately before the
   run, reusing the immutable `Content` rows.
2. **No guessing.** The current revision must be authored by the target. If another
   editor has saved after the target's run, the service raises `rollback_error`
   instead of reverting an interleaved history. A run that reaches the page's
   first revision also fails: there is no earlier state to restore.
3. **Atomic write.** Revision, `rollback` change tag, title/category/file/link
   projections, the operation-log row and the typed hook all commit or roll back
   together. The revision author is the performer; a performer with the `user.bot`
   right gets a bot-flagged revision. The default comment is
   `Reverted edits by <target> to last revision by <author>`.
4. **Permissions.** `core.rollback` is a new `core.Page` permission, mapped from
   `rollback` in `PERMISSION_MAP` and `MW_RIGHTS`, and seeded to the `sysop`
   group. Because rollback builds a revision through the normal write path, the
   performer also effectively needs `core.edit_page` and `core.apply_change_tags`
   (both already held by sysops and ordinary users).
5. **REST.** `POST /api/v1/pages/{id}/rollback` accepts `base_revid` and exactly
   one of `user_id` or `user` (username), with an optional `summary`, and returns
   the new revision using the existing revision serializer. Conflicts keep the
   standard `409 edit_conflict` envelope; domain failures use
   `{"error": {"code": "rollback_error", ...}}`.
6. **MediaWiki adapter.** `action=rollback` accepts `title` or `pageid`, `user`,
   `summary` and the MediaWiki `token` parameter (accepted for client
   compatibility, like the adapter's other write actions, because authentication
   is handled by the session/API credential classes). It returns a `rollback`
   object with `title`, `pageid`, `old_revid`, `new_revid` and `summary`, plus the
   historical `oldrevid`/`newrevid` spellings.
7. **Web UI.** History and recent changes render a CSRF-protected POST form for
   callers with the rollback right; it appears only on a page's current revision
   and posts `base_revid`, the target username and a safe `next` target. Success
   and domain failures are flash messages. Page-level protection is re-checked by
   the service, so a recent-changes link that is visible for a protected page is
   still refused if the caller lacks the level.
8. **Observability.** The service dispatches the normalized `operation` event
   with `event="page.rolled_back"` (details: new revision, target account,
   reverted revids and tags) and the typed `rollback.perform` action through
   `emit_rollback_performed()`.

## Consequences

- Rollback never rewrites or deletes history; it appends one revision whose slots
  point at older `Content` rows.
- A page whose current revision is not by the target is rejected rather than
  silently interpreted as a partial revert.
- The feature inherits every existing edit rule (blocks, cascading protection,
  interface namespace, suppression) because it calls the same permission helper.
- `RevisionTag` is recorded in the same transaction as the new revision, so a
  failed rollback leaves neither a revision nor a tag.
- Group counts change by one for `sysop` (`core.rollback`). No new table is
  needed; the only migration is an `AlterModelOptions` for the permission.

## Rejected alternatives

- **Roll back only the last revision.** MediaWiki users expect a whole
  consecutive run; stopping at one edit would require repeated clicks and would
  be indistinguishable from undo.
- **Find the target's revisions anywhere in the history.** That would revert
  other editors' work between the target's edits, which the feature explicitly
  avoids.
- **Rewrite the current revision in place.** Revisions are immutable and the
  project's audit/search projections assume append-only history.
- **Reuse `edit_page` with the earlier text.** It would copy canonical text and
  create new `Content` rows; `create_revision` with existing slot contents keeps
  content-addressed deduplication.
- **Require a separate `rollback` action in the protection model.** Rollback is
  an edit-shaped action; reusing `edit` protection matches MediaWiki and avoids a
  fifth protected action.

## Follow-up work

- Undo (`mw-undo`) shares the tag vocabulary but targets a specific revision and
  is a separate edit workflow.
- Recent-changes log-row interleaving (ADR 0034) may add rollback log rows.
- A bulk rollback tool would need explicit multi-page selection and throttling.
