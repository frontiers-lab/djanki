# ADR 0042: Account renaming

- **Status:** Accepted
- **Date:** 2026-12-13
- **Related:** [ADR 0005](0005-permission-ownership-and-object-checks.md),
  [ADR 0008](0008-block-model.md)

## Context

Djanki stores the account name on `WikiUser.username`, but many history and audit
rows keep a denormalized display name so a reader does not need a join to render a
revision, block, log entry or grant. MediaWiki's Renameuser extension renames the
account row, moves the user's own pages, and rewrites public log and recent-change
names. Djanki had no equivalent, so an account name could not be corrected or
usurped without editing the database and leaving stale names in history.

The account row already has a username column, so no schema change is required.
The work is a transactional service plus browser and REST surfaces.

## Decision

### Service boundary

`apps.user.services.rename.rename_user(user=..., new_username=..., performer=...,
reason="", move_pages=True)` is the only write path. It runs inside
`transaction.atomic()` and:

1. Calls `apps.core.permissions.require(performer, "change_user_rights")`. A
   superuser passes automatically; bureaucrats hold that permission.
2. Locks and reloads the target row (`select_for_update()`). A missing row raises
   `UserNotFound`.
3. Validates the new name through the shared
   `apps.user.services.accounts.validate_username`, which registration also uses:
   trimmed, non-empty, at most 150 characters, unique case-insensitively excluding
   the target itself. Failures become `InvalidUserRename`; a case-insensitive match
   against the current name is also rejected.
4. Writes `WikiUser.username` in place. The primary key, password, groups, grants,
   blocks, sessions, tokens and bot credentials are untouched, so every foreign key
   remains valid.
5. Rewrites denormalized display names (below).
6. Optionally moves `User:<old>` and `User talk:<old>` through the existing
   `apps.core.services.moves.move_page`, with `create_redirect=False`.
7. Emits `user.renamed` through the shared operation hook, recording the old and new
   names, the reason, and the moved/skipped page titles in `OperationLog.details`.

### Denormalized names

The following text snapshots are rewritten with `QuerySet.update()` in the same
transaction. They identify the renamed account as actor or target; foreign keys are
left alone.

- `Revision.author_name` where `author` is the user, and
  `Revision.patrolled_by_name` where `patrolled_by` is the user.
- `OperationLog.actor_name` where `actor` is the user, and
  `OperationLog.target_title` for `target_type="user"` rows carrying the user's id.
  Hidden blocks have no target id, so their `(hidden)` placeholder is preserved.
- `Block.blocked_by_name` / `Block.unblocked_by_name`. `Block` has no target-name
  text column; the target is a foreign key.
- `GroupGrant.granted_by_name` / `revoked_by_name`.
- `PageProtection.set_by_name` and `ProtectionLog.changed_by_name`.
- `ParagraphLock.holder_name`.
- `MergeProposal.proposer_name` and `MergeProposalItem.decided_name`.
- `ChangeTag.defined_by_name` and `RevisionTag.applied_by_name`.
- `AuthEvent.username` (the private audit label; `identifier_hash` is unchanged).

Page content, edit summaries, protection reasons, block reasons and other free-text
history are intentionally never rewritten.

### User pages

The service resolves the exact binding for `User:<old>` and `User talk:<old>` in the
`User` (2) and `User talk` (3) namespaces and calls `move_page` for each. Missing
pages are skipped silently. A page that is deleted, a redirect, whose target title is
already occupied, or that the performer may not move is recorded in
`RenameResult.skipped_pages`; it does not abort the rename. No redirect is left at
the old title, matching MediaWiki's suppressredirect behaviour.

### Surfaces

- Browser: `GET/POST /special/rename-user/` (`wiki-special-rename-user`) is listed in
  the Special:SpecialPages Tools section under `user.change_user_rights`. The form
  takes the current name, new name, reason and a move-pages checkbox, shows the
  resolved account, renders service errors, and shows a post-save summary with moved
  and skipped pages.
- REST: `POST /api/v1/users/{id}/rename` with
  `{"username": ..., "reason": ..., "move_pages": bool}`. It uses the same service
  and the shared `{"error": {"code", "message", "details"}}` envelope. Success
  returns `id`, `old_username`, `new_username`, `moved_pages` and `skipped_pages`.

## Consequences

- Renaming is atomic: a database or operation-log failure rolls the whole change
  back. Page-move failures are deliberately contained so a missing or occupied user
  page does not block an account rename.
- Historical revision and log rows show the current account name, which is the
  MediaWiki expectation for public history. Private `AuthEvent` labels are refreshed
  too, while their throttle hashes keep the identifier used at the time.
- The performer still needs the page rights that `move_page` enforces. A bureaucrat
  without `core.move_page`/`core.edit_page` completes the rename and sees the user
  pages reported as skipped; a superuser or sysop moves them. This keeps the page
  service's permission checks authoritative instead of introducing an override.
- No migration is required: no new columns or constraints are added.

## Alternatives considered

- **Rewrite only `WikiUser.username`.** Rejected: revision, block and log lists would
  keep the old name, and readers would see two names for one account.
- **Loop over page revisions and rewrite text.** Rejected: page content, summaries
  and reasons are history, not name snapshots.
- **Bypass `move_page` permissions with a system actor.** Rejected: it would let an
  account rename move protected or suppressed pages without the normal checks.
- **Add a `rename_user` permission.** Rejected for now: `user.change_user_rights`
  already identifies bureaucrats, and the task requires no new seeded permission or
  migration.
