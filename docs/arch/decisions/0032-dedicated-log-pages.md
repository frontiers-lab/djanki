# 0032 — Dedicated operation-log pages

- Status: Accepted
- Date: 2026-12-13
- Spec: `docs/superpowers/plans/2026-12-13-followups.md` (Workstream G)

## Context

The wiki already records every write operation in the append-only
`special.OperationLog` and exposes it three ways: the unified listing at
`/special/log/`, the read-only REST history at `/api/v1/operations/`, and the
MediaWiki-compatible `list=logevents` module. The protection log has its own
listing at `/special/protection-log/`.

MediaWiki also offers `Special:Log/<type>` pages that focus one log type. The
feature survey still lists delete, block, rights, upload, move and patrol as
gaps: callers can filter the unified log by event name, but there are no stable
per-type URLs, no type-specific formatting (expiry, group delta, size), and no
navigation from an event row to its log.

The existing constraints stay in force: writes go through services, read views
must not leak deleted or suppressed material, listings are declarative and
paginate at 50, and every user-facing string is translatable.

## Decision

1. **One route per MediaWiki log type.** `/special/log/<log_type>/`
   (`wiki-special-log`) serves `delete`, `block`, `rights`, `upload`, `move` and
   `patrol`. Unknown types return 404. The unified `/special/log/` listing keeps
   its existing slug, filters and output. Protection is deliberately excluded
   because `/special/protection-log/` already owns that history; a protect tab
   would duplicate the protection listing's richer old/new/cascade model.
2. **Reuse the declarative listing framework.** `apps.special.services.catalog.
   logs` defines one `Listing` per type and `get_log_listing()` selects it. The
   generic `Listings` contract gains an optional `decorate(request, objects)`
   bulk hook. The web view is a thin dispatcher; both the generic listing route
   and the log route share `_render_listing()`, which owns the read check,
   `required_action` check, parameter validation, 50-row pagination and the
   optional log tab strip.
3. **Event maps live with the read model.** `LOG_TYPE_EVENTS` maps each type to
   its operation events (`user.rights_changed` and `page.patrolled` are included
   even though `list=logevents` does not yet expose them), and `EVENT_LOG_TYPES`
   drives the unified log's event links. The mappings are shared by the listings
   and the web view rather than copied into templates.
4. **Columns and formatting.** Every page shows timestamp, action, target,
   performer, reason and event-specific details: block expiry and flags, the
   added/removed groups for rights, byte size and file revision for uploads, the
   old → new title for moves, and the patrol state plus revision for patrol.
   Targets link to the page, file, revision or contributions view; performers
   link to contributions when they are accounts. The page namespace is resolved
   once per page through the decorate hook, so rendering stays at a constant
   query count.
5. **Visibility.**
   - All log pages first run `visible_operation_history`, so delete/restore rows
     are hidden from callers without `core.delete_page` or `core.suppress_page`.
   - `visible_log_history` additionally hides page, revision and file targets
     that are deleted from callers without the deleted-content right, and page or
     revision targets that are suppressed from callers without
     `core.suppress_page`. Patrol rows point at revisions, so a suppressed
     revision never leaks through the patrol log. Block rows targeting an IP or
     range are hidden without `user.block_user`, matching the REST history.
   - The block log page requires `user.block_user` through `required_action`.
     MediaWiki's block log is normally public, but this wiki already restricts
     the active-block listing and redacts IP block targets in REST operation
     history. Reusing that established rule keeps IP-shaped block data behind
     the block right and is the safer default.
   - The rights, upload, move and patrol pages require only `core.read`;
     suppression filtering still applies row by row.
6. **Filters and navigation.** Each page accepts `target` (partial title match),
   `performer` (account name) and `days` (1–3650, blank means all time). A tab
   strip links the unified log and every dedicated page; the unified log's event
   cells link to the matching dedicated page; the block and user-rights screens,
   the upload form and the move form link to their logs; and the special index
   gains a Logs section. New strings use `gettext`/`{% ui %}` and ship with
   Simplified Chinese translations.

## Consequences

- Operators get stable `Special:Log/<type>` URLs without a second query path:
  every page reads the same `OperationLog` rows through the same selector.
- The delete log is the only page whose rows can be entirely hidden from a
  caller with read access. That is intentional and mirrors the unified log and
  REST history rather than returning 403.
- `list=logevents` is unchanged and still supports its own type map; the two
  maps must be kept in sync when a new event is introduced. Rights and patrol
  are intentionally only exposed in the web pages for now.
- The new `decorate` hook is generic but currently used only by logs. Other
  listings can adopt it when a cell needs related data without an N+1 query.
- No migration is required: the pages are read-only projections over the
  existing operation log.
