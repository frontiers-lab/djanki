# 0026 — Change tags v1

- Status: Accepted
- Date: 2026-12-13

## Context

MediaWiki lets editors and software attach named change tags to revisions (for
example `mw-undo`, `mw-blank` or `rollback`) and exposes them through recent
changes, revision history and the action API. Djanki had no tag storage, so the
upcoming rollback and undo work had nowhere to record why a revision exists, and
the MediaWiki adapter could not accept or filter `tags`.

The tag vocabulary is site-managed: a tag must exist before it can be applied, and
deactivating one must not rewrite history. Tags are revision-scoped; they are not
page categories, protection levels or free-form revision comments.

## Decision

1. **Two models.** `core.ChangeTag` is the registry: a unique 1–64 character slug
   `name`, optional `display_name`/`description`, an `active` flag, and the
   defining actor snapshot. `core.RevisionTag` applies one tag to one revision with
   a unique `(revision, tag)` constraint and an `(tag, revision)` index. The tag FK
   is `PROTECT`, so deleting a tag with history is intentionally impossible; only
   deactivation is supported. Applying actors are snapshotted (`applied_by` /
   `applied_by_name` / `applied_at`).
2. **Migration and seeding.** One core migration creates the tables and seeds the
   MediaWiki-compatible built-ins (`rollback`, `mw-undo`, `mw-manual-revert`,
   `mw-replace`, `mw-blank`). The reverse operation removes only those names.
   `manage.py seed_change_tags` reruns the same idempotent helper.
3. **Service boundary.** `apps/core/services/tags.py` owns resolution and writes.
   `resolve_tags` rejects unknown names (`unknown_tag`) and, for application,
   inactive ones (`inactive_tag`), and requires `core.apply_change_tags`.
   `define_change_tag` and `set_change_tag_active` require
   `core.manage_change_tags`.
4. **Atomic write path.** `create_revision` accepts an optional `tags` sequence and
   writes `RevisionTag` rows inside the revision transaction, after slots. Page
   create, edit, move, swap, delete and restore pass tags through. Delete, restore,
   protection and upload write no revision, so they validate tags and record the
   names in `OperationLog.details["tags"]`. An invalid or unauthorised tag rolls
   back the whole operation.
5. **Event contract.** `revision.created` gains an additive `tags` array within
   envelope version 1.
6. **Permissions.** `core.manage_change_tags` is seeded to sysops.
   `core.apply_change_tags` is seeded to `user`, `autoconfirmed`, `sysop` and
   `bot`. `MW_RIGHTS` maps `managechangetags`, `applychangetags` and `changetags`.
7. **REST.** Revision serializers expose `tags`; page create/edit (and the other
   page write serializers) accept `tags`; `/api/v1/recent-changes/?tag=NAME`
   filters; list endpoints use a one-query prefetch so tags never cause N+1.
8. **MediaWiki adapter.** `action=edit/delete/undelete/protect/upload/move` accept
   pipe-separated `tags`; `prop=revisions` supports `rvprop=tags`;
   `list=recentchanges` emits `tags` and honours tag names in `rcshow`/`rchide` and
   `rctag`/`tagfilter`; `action=maniptags` adds/removes tags through the service.
9. **Web UI.** Edit/create/upload forms accept comma-separated tags, history and
   recent-changes rows render tag chips, and recent changes accepts `?tag=`.

## Consequences

- Tags are first-class revision metadata without changing the revision or slot
  model. Consumers that ignore the additive event field keep working.
- Deactivation is the only retirement path. A future delete-with-usage policy would
  need to detach applications or make the FK nullable, which is why the current FK
  is `PROTECT`.
- The tag list on a revision follows application order (`RevisionTag.id`), not
  alphabetical order, so a UI can show the order an action supplied.
- Recent-changes tag filtering joins the application table; `distinct()` and the
  `(tag, revision)` index keep pagination correct and inexpensive.
- Automatic tags (for example bot or new-page tags) and log-row interleaving are
  deliberately out of scope for v1.

## Rejected alternatives

- **Store tags as a JSON field on `Revision`.** It would make filtering and
  per-tag indexes awkward and bypass the registry's permission model.
- **Put tags in the properties slot.** Properties drive title/category projections
  and are client-editable; tags are server-validated site metadata.
- **Delete tags with usage.** MediaWiki keeps tag definitions and hides them;
  cascading deletion would either lose audit data or force nullable application
  rows.
- **Apply tags in a second transaction after the revision.** A failure would leave
  an untagged or partially tagged revision, which is exactly the inconsistency the
  atomic write path prevents.

## Follow-up work

- Rollback/undo implementations use the `rollback` and `mw-undo` tags (ADR 0031).
- Grouped recent changes and log-row interleaving (ADR 0034).
- A tag-management special page; v1 exposes definition only through the service
  and shell.
