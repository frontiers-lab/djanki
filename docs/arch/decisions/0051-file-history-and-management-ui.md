# ADR 0051 — File history and management UI

- **Status:** Accepted
- **Date:** 2026-12-13
- **Depends on:** [ADR 0021](0021-file-description-pages.md),
  [ADR 0038](0038-browser-moderation-actions.md)

## Context

The file app already keeps immutable `FileRevision` metadata and the REST upload
accepts `base_revision`, but the browser surfaces stopped at first upload. A
reader could open `/wiki/File:{name}` and download the current bytes, but could
not see earlier versions, upload a replacement, or delete, protect and move the
file from the browser. The upload view never forwarded a base revision, so a
browser replacement of an existing title would always fail with a conflict, and
there was no way to inspect or restore a deleted upload.

The title, binary and description page are three linked records. Any management
action must keep them consistent: the `File` row is projected from the
description page's primary title, the description page is an ordinary
`core.Page`, and `FileRevision` rows plus their stored objects are the audit
trail. The existing services already expose the needed primitives:
`upload_file()` versions a title, `move_file()` moves the row and its page,
`delete_page()` / `restore_page()` own page lifecycle and projections, and
`protect_page()` owns protection.

## Decision

### Version history

- The file page renders the newest 50 versions, newest first. Each row shows the
  version number, upload timestamp, uploader, byte size, MIME type, comment and a
  download link; the file's `current_revision` is marked with a `Current` chip.
  The bound keeps the page cheap without adding pagination state to the read
  route; `/api/v1/files/{id}/revisions/` already paginates the complete history.
- `GET /api/v1/files/{id}/revisions/{revision_id}/download` streams one retained
  version as an attachment. Live files follow the ordinary read right. A version
  of a soft-deleted file is returned only to callers holding the
  deleted-content review right (`core.delete_page` or `core.suppress_page`),
  matching how deleted page revisions are hidden. `file_revision_for_read()`
  raises the same `file_not_found` domain error as a missing revision.
- No model field is added. `FileRevision` already stores every value the table
  needs, including its own `storage_key`, `original_name`, size, MIME type,
  uploader and comment.

### New-version upload

`UploadFileForm` gains a hidden `base_revision`. `/upload/?title=File:{name}`
resolves the live file, preloads its title and current revision id, and labels
the form "Upload a new version". The view forwards the value to
`upload_file(base_revision=...)`. A stale base raises `FileConflict`; the view
re-renders with status `409`, keeps the posted category rows and shows the
posted file name and size. The browser cannot repopulate a file input, so the
notice tells the uploader to choose the file again after reloading. Any file
title not already live keeps the original new-file flow with no base revision.

### Delete and restore services

- `delete_file(file_id, performer, reason, base_revid)` soft-deletes the
  `File` (`is_deleted=True`) and, when a description page exists, calls
  `delete_page()` with the page's displayed revision. Stored objects and every
  `FileRevision` row remain untouched, so the upload stays inspectable and
  restorable. A legacy file without a description page is deleted from its row
  alone and therefore ignores `base_revid`.
- `restore_file(file_id, performer, reason, base_revid)` refuses when another
  live `File` now owns the title, restores a deleted description page through
  `restore_page()` (rebuilding title and file-usage projections), and then
  clears `is_deleted`. It also restores a legacy file that never had a page.
- Both operations run in `transaction.atomic()`, emit `file.deleted` /
  `file.restored` operation-log rows, and add those events to the delete log and
  to the events hidden from callers without the deleted-content right.

### Permission choice

File deletion **reuses `core.delete_page`** instead of seeding the built-in
`file.delete_file` permission. `core.delete_page` already means "may delete
content", is granted to the `sysop` group, and is the right checked by
`delete_page()` for the description page. Seeding `file.delete_file` for a group
would change every documented group-size assertion, and a second right would let
a caller delete the binary while still being denied the page (or the reverse),
producing a half-deleted pair. Page protection, blocks and the interface right
continue to apply through `delete_page()`; a file with no description page only
needs the global delete right. Restoration uses the same right, matching
`restore_page()`.

### Browser surfaces

- `/wiki/File:{name}` remains the entry point. It shows the version table, a
  Download link for the current bytes, and "Upload a new version" when the
  caller holds `file.upload_file`.
- `/delete/File:{name}` detects a live `File` and calls `delete_file()`; it also
  handles a legacy file whose title has no description page, where ordinary
  title resolution finds nothing. `/undelete/File:{name}` detects a deleted file
  and calls `restore_file()` instead of restoring only the description page.
- `/move/File:{name}` calls `move_file()`, which moves the description page with
  a redirect and renames the `File` row in the same transaction. The file branch
  hides the page-only redirect checkbox and explains that the redirect is
  automatic.
- `/protect/File:{name}` needs no new code: the existing protect form resolves
  the File-namespace description page and calls `protect_page()`, and the file
  page already renders the Protect action for permitted callers.
- A deleted file visited by a reader without the deleted-content right returns
  the ordinary 404. A moderator sees the retained facts and versions plus a
  Restore link; the existing `/special/deleted-pages/` listing is unchanged
  because it is driven by page title bindings.

## Consequences

- A browser user can now perform the full file lifecycle without the API:
  upload, version, inspect history, download any retained version, move,
  protect, delete and restore.
- Deletion is soft everywhere. Storage is never purged by this surface, so an
  administrator can always inspect or restore a mistaken deletion; operators who
  need storage reclamation must do it out of band after a retention decision.
- The stale-base rule is unchanged from the service contract: a concurrent
  version upload cannot be silently overwritten, and the 409 keeps the poster's
  metadata so the retry is easy.
- `file.deleted` / `file.restored` join the delete log and the deleted-content
  visibility set, so recent changes and MediaWiki `logevents` do not reveal a
  deleted upload to ordinary readers.
- The file page issues one revision query and uses `select_related("uploaded_by")`;
  the 50-row cap bounds template cost. No new dependency, model or migration is
  introduced.

## Rejected alternatives

- **A new `file.delete_file` group permission.** Rejected because it would
  diverge from page deletion, require a group-seeding change, and let binary and
  description-page rights drift apart. The built-in Django permission remains
  available to custom grants but is not the browser gate.
- **Hard-deleting storage and `FileRevision` rows.** Rejected: it makes
  accidental deletions unrecoverable and destroys the audit history the version
  table exists to show.
- **Purging only the description page on delete.** Rejected: the file would stay
  live while its page and metadata disappeared, producing the opposite of the
  intended soft delete.
- **Paginating the version table in the read view.** Rejected for now: the API
  already paginates the full history, and a 50-row bound covers ordinary files
  without adding query state to the canonical file URL.
- **A separate file-delete route.** Rejected: `/delete/{title}` and
  `/undelete/{title}` already carry the confirmation form, CSRF token, reason
  and optimistic base revision; branching on the File namespace keeps one
  moderation surface.
