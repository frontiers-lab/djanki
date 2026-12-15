# Special App

`apps.special` owns operational read models and query views for wiki management
pages. The initial operation history endpoint is `GET /api/v1/operations/`.

## Scope

- `OperationLog` is an append-only unified log for page creation/edit/move/delete/
  restore, protection, block/unblock and file events.
- Filter history by event, target type/id/title, and inclusive `since`/`until`
  timestamps; results are paginated and require `core.read`.

## Interfaces

- `OperationLog` subscribes to the core `operation` hook. Domain events and the log
  row are written in the same transaction.
- All views require the permission service's checks; anonymous access follows
  `SiteConfig.anonymous_read`.

## Listing framework

`services/listings.py` defines `Column`, `Param` and `Listing` plus the `LISTINGS`
registry, `get_listing`, `listing_sections` and `resolve_params`. Each listing
supplies a `source(request, params)` returning a `QuerySet` or a sequence and a
`row(obj)` returning pre-formatted cells. `services/cells.py` builds `{"text",
"url"}` cells for pages, titles, revisions and plain values. `services/visibility.py`
applies the same suppressed filter as `visible_pages`. Deleted pages are filtered
by the source only for callers without `can_view_deleted`, so delete-capable
admins can still audit delete history. The delete/restore log rows require
`can_view_deleted`. Migration 0009
backfills the link projections for existing wikis; `manage.py rebuild_link_bindings`
remains the repair command. A listing may also supply an optional `decorate`
hook; the renderer calls it once with the page's objects so related values can be
bulk-resolved without an N+1 query (the dedicated logs use it for page namespaces).
The generic web view paginates at 50, requires `core.read`, and honours a listing's
`required_action` (the block list needs `user.block_user`).

The catalogue covers new pages, broken/double redirects, lonely pages, redirects,
all pages, protected pages/titles, the protection log, short/long pages, most
revisions/categories, uncategorized pages, categories, files
(all/new/unused/uncategorized/duplicates/media/MIME), most linked files,
unused/most transcluded templates, unused categories, active
user/IP/range blocks (ADR 0012), active users, user contributions, users, groups and
the operation log. Link reports cover wanted pages/templates/categories/files,
what-links-here, most-linked pages, related changes, external-link search and lonely
talk pages. `/special/page-info/`, `/special/category-tree/`,
`/special/statistics/`, `/special/version/` and `/special/namespaces/` are bespoke
views built from the same projections; `/special/random/` redirects to a random
visible page.

### Remaining reports

ADR 0057 fills the remaining MediaWiki-style maintenance and report pages. They
are ordinary catalogue listings unless noted:

| Route | Behaviour |
| --- | --- |
| `/special/prefix-index/` | Active primary titles filtered by normalized `prefix` and `namespace` |
| `/special/deadend-pages/` | Live non-redirect pages with no active outbound link |
| `/special/ancient-pages/` | Live pages ordered by creation time, oldest first |
| `/special/fewest-revisions/` | Live pages ordered by ascending `revision_count` |
| `/special/without-interwiki/` | Pages with no link whose target uses a registered `InterwikiPrefix` |
| `/special/list-admins/` | Read-only list of accounts in the `sysop` group |
| `/special/list-bots/` | Read-only list of accounts in the `bot` group |
| `/special/tracking-categories/` | Active `is_tracking` category bindings with visible member counts |
| `/special/unpatrolled-pages/` | Unpatrolled current revisions; requires `core.patrol_revision` |
| `/special/pages-with-prop/` | Narrow property report for `defaultsort` and optional `displaytitle` |
| `/special/uncategorized-categories/` | Category pages with no parent category |
| `/special/uncategorized-templates/` | Template pages with no category |
| `/special/uncategorized-images/` | Image files whose description page has no category |

Every page-based source applies `apply_visibility`, so suppressed pages and
revisions stay hidden from callers without review rights. `UnpatrolledPages` is
the only one with an extra `required_action`; `ListAdmins` and `ListBots` are
readable by any caller with `core.read`.

`PagesWithProp` is intentionally narrower than MediaWiki `page_props`: Djanki
stores properties in the JSON properties slot, so it reads
`properties.default_sort_key` for `prop=defaultsort` and the optional
`properties.display_title` key for `prop=displaytitle`. SQL prefilters rows by
the JSON key text and the source verifies the parsed value. Unknown property
names return no rows. See ADR 0057.

`/special/random-in-category/`, `/special/random-in-namespace/` and
`/special/random-redirect/` are bespoke redirect views rather than listings. They
accept `category` or `namespace` query parameters, choose from visible pages (or
visible redirects), and return 404 when no candidate exists. The special index
links all four random tools.

### Dedicated logs

`/special/log/<log_type>/` renders one MediaWiki-style log type from the unified
`OperationLog`: `delete`, `block`, `rights`, `upload`, `move` and `patrol`. Unknown
types return 404, and the unified `/special/log/` listing is unchanged. The catalogue
lives in `services/catalog/logs.py`; `get_log_listing()` selects a declarative
`Listing` and the shared web renderer supplies filters and 50-row pagination. Each
page shows timestamp, action, target, performer, reason and type-specific details
(block expiry/flags, added/removed groups, upload size, old → new title, patrol
state). Targets link to the page, file, revision or contributions view, and the
page namespace is resolved through the listing's `decorate` hook in one query.

Filters are `target` (partial title), `performer` and `days` (1–3650, blank means
all time). `services/operations.py` exposes `LOG_TYPE_EVENTS` / `EVENT_LOG_TYPES`
and `visible_log_history()`: delete/restore rows require `core.delete_page` or
`core.suppress_page`; deleted targets require `can_view_deleted`; suppressed pages
and revisions require `core.suppress_page`; IP-shaped block rows require
`user.block_user`. The block log page itself requires `user.block_user`, while the
rights, upload, move and patrol pages require only `core.read`. The unified log's
event cells link to the matching dedicated page, every log page carries a tab strip,
and the block, rights, upload and move screens link to their logs. The special index
gains a Logs section. See ADR 0032.

### Protection log

`/special/protection-log/` renders `core.ProtectionLog` newest first with page,
action, old → new level, cascade, expiry, performer, reason and time. Filters are
`page` (normalized partial title), `action`, `level` (the new level), `expiry`
(`indefinite`, `expired`, `active` or `soon`) and `performer`. `soon` uses
`DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`; `active` means any unexpired row, so it
includes rows that `soon` selects. The source applies `apply_visibility(...,
lookup="page")` and hides soft-deleted pages from callers without
`can_view_deleted`; delete-capable admins can audit them, while suppressed history
never leaks to readers without the review rights. No bespoke view exists: the
generic listing renderer supplies pagination and the filter form.

## User and rights pages

| Route | Permission | Behaviour |
| --- | --- | --- |
| `/special/user-rights/` | `user.change_user_rights` | Load an account, add/remove groups with a reason and optional expiry, and show grant history |
| `/special/group-rights/` | `core.read` | Group × permission matrix with labels, descriptions and member counts |
| `/special/block/` | `user.block_user` | Block a username, IP or CIDR range with reason, expiry, autoblock, no-create, no-email, talk-page and hide-user options |
| `/special/unblock/` | `user.unblock_user` | Lift active blocks for a username, IP or CIDR range, or one row by `#123` block id |

These pages call `apps.user.services.rights` and `apps.user.services.blocks`; they add
no new write path. The `users` listing accepts `prefix` and `group` parameters, and
`active-users`/`users` rows link to `/contributions/<name>`.

The `blocks` listing adds a `Restrictions` column (`hidden`, `no email`,
`talk allowed`, `soft`) and an id-based `Unblock` link. Its row renderer receives the
requesting user and calls `Block.display_target_for(user)`, so a `hide_user` target is
shown as `(hidden)` to callers without `user.hide_user` (including callers who hold
`user.block_user` but not the hide right).

## Tag administration

`GET/POST /special/tags/` (`wiki-special-tags`, alias `/wiki/Special:Tags`) is the
browser surface for the change-tag registry described in ADR 0026. It lists
`core.ChangeTag` rows with name, display name, description, active state, usage
count, definer and definition time, filtered by `q` and `active` and paginated at
50. The listing requires `core.read`; the definition form and the per-row
activate/deactivate buttons require `core.manage_change_tags` and are CSRF
protected. All writes call `define_change_tag` / `set_change_tag_active`, so the
page adds no domain path, and deactivation never removes historical
`RevisionTag` rows. The special index links the page behind the manage
permission. See ADR 0034.

## Maintenance actions

`GET /special/maintenance/` lists the projection rebuilds (title, category,
link, file usage, template and interface-message bindings), content garbage
collection, search-index rebuild and remote push, CheckUser purge, watchlist
and protection-expiry notification sweeps, user-rights sync and session
pruning (ADR 0078). The directory and each CSRF-protected
`POST /special/maintenance/<slug>/` require the dedicated
`core.run_maintenance` right (seeded to sysops); the special index only links
the directory, and only lists permission-gated listings, for holders.
`mode=check` (where supported) is read-only, `mode=run` writes and records one
`maintenance.*` operation-log row, and destructive or mail-sending actions
additionally require `confirm=yes`. Operators also see a Job/Outbox status
panel (counts plus unfinished jobs and pending events, never payloads).
`Special:Version` shows plugin/hook diagnostics to `core.manage_site_config`
holders only.

## Non-goals

- No new write paths — special pages orchestrate existing services.
- Account self-service belongs to the user app and `/preferences/`. The one
  exception is `Special:BotPasswords`, which is a dedicated owner-scoped view of the
  same bot-credential service and the same shared card as preferences; broader
  profile, password, email and session management stays in preferences.
