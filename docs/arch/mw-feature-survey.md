# MediaWiki feature survey and Djanki gap analysis

Date: 2026-12-06
Status: living document
Sources: MediaWiki.org help pages (`Help:Recent changes`, `Help:Preferences`,
`Help:User rights`, `Help:Blocking users`, `Help:Watchlist`, `Help:Reset password`,
`Help:Email confirmation`, `Manual:Autoconfirmed`), the MediaWiki API documentation,
and an audit of this repository at `b38f5e8`.

This survey is the input to the user and user-rights module. It records the whole
MediaWiki feature surface we compared against, marks what Djanki already does, and
states what is still missing. It is deliberately broader than the module itself: the
last section turns the gap list into priorities, and a feature is not "done" merely
because the module below implements a related piece.

Legend:

- **Implemented** — present and exercised by tests.
- **Partial** — a working subset exists; the missing part is named.
- **Gap** — absent.
- **Out of scope** — needs a subsystem Djanki intentionally does not have.

## 1. Reading, editing and content

| Area | MediaWiki behaviour | Djanki status |
| --- | --- | --- |
| Page views | Namespaces, talk pages, redirects, section anchors, printable view | **Implemented** for read/render/redirects; printable view is a **Gap** |
| Editing | Wikitext, edit summary, minor flag, preview, show changes, section editing | **Implemented** for separate content and property editors (aliases, categories, infobox rows), summary and minor; preview/show-changes and section editing are **Gaps** |
| Markdown | Not native in MediaWiki | **Implemented** as Djanki's default content model (ADR 0015) |
| Edit conflicts | Three-way merge UI, section-level conflict | **Partial**: `base_revid` conflicts and paragraph merge proposals exist; wikitext three-way merge UI is a **Gap** |
| History | Per-page history, byte sizes, tags, patrol markers, revision deletion | **Partial**: history, diffs and suppression exist; patrol markers and per-row byte sizes are **Gaps** |
| Diffs | Wikitext diff, rendered diff, mobile diff | **Partial**: unified text and semantic property diffs; rendered diff is a **Gap** |
| Categories | Category pages, sort keys, hidden categories, tracking categories | **Partial**: category projection, browser membership editing, subcategory listings, rename handling, member/history APIs, effective sort keys, `__HIDDENCAT__` and hidden script-error/template-loop tracking categories |
| Templates | Transclusion, parameters, parser functions, Lua | **Partial**: bounded transclusion, include directives, nested parameter defaults, core parser functions, sandboxed Lua modules (`#invoke`), `mw.language`, `mw.site.stats` and a per-render CPU budget; `mw.html` and full parser parity are **Gaps** |
| Files | Upload, description pages, licenses, categories, image maps, thumbnails, file history, usage | **Implemented** for storage, metadata, revisions, usage, thumbnails, description pages and file categories; non-numeric image sizing is a **Gap** |
| Search | Full-text search, namespace filters, did-you-mean, prefix search | **Partial**: revision-synced search, prefix search and namespace-aware results; suggestions are a **Gap** |
| Interlanguage links | Language links and language selector | **Gap** (interface language switching exists) |
| Interface messages | `MediaWiki:` namespace, `editinterface`, language subpages, `Common.css`/`Common.js` | **Implemented** (ADR 0019); Sidebar/gadgets and plural override syntax are **Gaps** |
| Extensions and hooks | `$wgHooks`/HookContainer, extension registration | **Implemented** as in-process typed action/filter contracts and a plugin host (ADR 0020); out-of-process extensions are **Out of scope** |
| Page assessment / flagged revisions | Pending changes, stable versions | **Out of scope** (needs a review-queue subsystem) |

## 2. Page management

| Feature | MediaWiki | Djanki |
| --- | --- | --- |
| Move/rename | Move with redirect, suppress redirect, swap | **Implemented** (`move_page`) |
| Delete/undelete | Soft delete, revision restore, reason | **Implemented** |
| Protect/unprotect | Edit/move/create cascading protection, expiry, log | **Implemented**; expiry notifications are a **Gap** |
| Revision suppression | Hide revisions and log entries from readers | **Implemented** (`suppress_revision`) |
| Pending changes | Review before publication | **Out of scope** |
| Page info | `action=info`, protection, watchers, page props | **Partial**: special page info and API info; watcher counts are a **Gap** |

## 3. Recent changes — complete page checklist

MediaWiki's `Special:RecentChanges` is more than a chronological revision list. A
complete implementation has the following pieces. The "Djanki" column describes the
state before this module; the module then closes the items marked "module" in the
implementation section of the design.

### 3.1 Query parameters and filters

| Parameter / filter | Meaning | Djanki before | After this module |
| --- | --- | --- | --- |
| `days` | Maximum age in days | **Gap** | Implemented |
| `limit` | Maximum rows (500 default cap, 5000 by URL) | Fixed 50/page | Implemented (bounded) |
| `namespace` | One or more namespaces | **Gap** | Implemented |
| `hidebots` / `bots` | Hide/show bot edits | **Gap** | Implemented |
| `hideminor` / `minor` | Hide/show minor edits | **Gap** | Implemented |
| `hideanons` | Hide anonymous edits | **Gap** | Implemented |
| `hideliu` | Hide logged-in edits | **Gap** | Implemented |
| `hidemyself` | Hide the reader's own edits | **Gap** | Implemented |
| `hidepatrolled` | Only unpatrolled edits | **Gap** (no patrol model) | Implemented with patrol |
| `tagfilter` | Filter by change tag | **Gap** (no tags) | Implemented |
| `hidecategorization` | Hide category membership changes | **Gap** | **Gap** (categories are a property slot, not separate RC rows) |
| `hidelog` | Hide log actions | **Gap** | **Gap** |
| `subpageof` | Only subpages of a page | **Gap** | **Gap** |
| `from`/`to` | Timestamp window | **Gap** | Not exposed; `days` covers the common case |
| Changes since last visit | Per-user watermark | **Gap** | Implemented |

### 3.2 Row content

| Row element | MediaWiki | Djanki before | After |
| --- | --- | --- | --- |
| `diff` link | Difference to the previous revision | **Gap** in recent changes | Implemented |
| `hist` link | Page history | **Gap** | Implemented |
| Page link | Current title | Implemented | Implemented |
| Timestamp | User timezone | Implemented (server timezone) | User timezone via preferences |
| Byte change | Green/red `(+N)`/`(-N)`, bold over 500 | **Gap** | Implemented |
| New-page flag | `N` | **Gap** | Implemented |
| Minor/bot flags | `m` / `b` | Implemented as chips | Implemented |
| Unpatrolled flag | `!` | **Gap** | Implemented |
| User page link | For registered editors | **Gap** (plain name) | Implemented |
| Talk link | User talk page | **Gap** | Implemented |
| Contributions link | For anonymous editors | **Gap** | Implemented |
| Watchlist emphasis | Bold watched titles | **Gap** | Implemented |
| Edit summary | Comment | Implemented | Implemented |
| Tags | Change tags, rollback tags | **Gap** (no tag registry) | Implemented (registry, application, API, RC filtering and `action=rollback`) |
| Log rows | Block/delete/protect/upload/move rows interleaved | **Gap** | **Gap** (unified operation log exists; see §9) |
| Thanks / rollback links | Extension-level actions | Out of scope | Out of scope |
| ORES / quality filters | Machine-learning predictions | Out of scope | Out of scope |

### 3.3 Presentation and delivery

| Feature | Djanki before | After |
| --- | --- | --- |
| Enhanced/grouped-by-page view | **Gap** | **Gap** (flat table remains) |
| Live updates | **Gap** | **Gap** |
| Filter bookmarks | **Gap** | **Gap** |
| Highlighting rules | **Gap** | **Gap** |
| RSS/Atom feeds | **Gap** | Implemented (basic feed) |
| Transclusion (`{{Special:RecentChanges}}`) | **Gap** | **Gap** |
| Mobile layout | Design-system responsive table | Same |

### 3.4 Behavioural rules

- Deleted pages and suppressed revisions never appear; suppression hides the row from
  readers without the review right. **Implemented.**
- Bot edits are included by default and can be hidden. **Implemented** after this module.
- Moves and deletions update how old rows resolve. **Partial**: links resolve through
  the title binding; log rows are not interleaved.
- The list is bounded by a maximum age (`$wgRCMaxAge`, 90 days by default). **Gap**;
  this module bounds `days` to 3650 and caps `limit`.

## 4. Watchlist

| Feature | Djanki before | After |
| --- | --- | --- |
| Watch/unwatch from a page | Implemented | Implemented |
| Watchlist page | Implemented | Implemented |
| Raw watchlist edit / clear | **Gap** | **Gap** |
| Changes since last visit | **Gap** | **Gap** |
| Hide minor/bot, days, limit | **Gap** | Implemented in preferences and on the page |
| Email notification on change | **Gap** | **Gap** (no notification subsystem) |
| Watch on edit / watch on create | **Gap** | Implemented as preferences |
| Watchlist expiry | **Gap** | **Gap** |

## 5. Users and accounts

| Feature | MediaWiki | Djanki before | After |
| --- | --- | --- | --- |
| Account creation | `Special:CreateAccount`, optional email | Implemented `/register/` | Implemented; respects `no-create` blocks |
| Sign in / sign out | Session, remember me, bot passwords | Implemented; bot passwords via API | Implemented: two login tiers (browser session or 30-day remembered), device list and revocation in preferences, bot-password self-service. Remembered lifetime is 90 days (MediaWiki commonly 180); configurable |
| Password change | Current password + new password | **Gap** | Implemented |
| Password reset | Email token, rate-limited | **Gap** | Implemented |
| Email confirmation | Token sent to the address | **Gap** | Implemented |
| Email this user | `Special:EmailUser`, opt-out | **Gap** | Implemented |
| Preferences | Profile, i18n, signature, email, appearance, editing, RC, watchlist, search, gadgets, notifications | **Gap** | Implemented for profile, i18n, signature, email, RC, watchlist and password; appearance/gadgets/notifications remain gaps |
| User page / talk page | Standard namespaces | Namespaces exist; no links or profile | Links and a contributions/profile page implemented |
| Contributions | Per-user list, namespace/month filters, top edits | Listing exists, not linked | Per-user page with namespace filter; month/top-edit filters are gaps |
| User profile | Not core (SocialProfile extension) | **Gap** | Basic profile page implemented |
| Bot passwords | `Special:BotPasswords` | API only | API plus preferences self-service for users with `user.bot`; per-credential expiry and revocation |
| 2FA | Extension | Out of scope | Out of scope |
| Central/global accounts | CentralAuth | Out of scope | Out of scope |
| Thanks / Echo notifications | Extensions | Out of scope | Out of scope |
| User rename | `Special:RenameUser` | **Gap** | **Gap** (title/user history rewrite is a separate subsystem) |

## 6. User rights and groups

| Feature | MediaWiki | Djanki before | After |
| --- | --- | --- | --- |
| Rights bundled into groups | Yes | Implemented (`GROUP_PERMISSIONS`) | Implemented |
| Implicit groups | `*`, user, autoconfirmed | `user` on registration; `autoconfirmed` never granted | Autoconfirmed promotion implemented |
| Manually assigned groups | bot, sysop, bureaucrat, suppress, interface-admin | Seeded, no management UI | `Special:UserRights` + API |
| `Special:ListGroupRights` | Group × right matrix | **Gap** (groups listing only) | Implemented |
| `Special:ListUsers` filters | Group, prefix, creation | Listing exists, no filters | Group/prefix filters implemented |
| `Special:UserRights` | Load user, check groups, reason, expiry, log | **Gap** | Implemented |
| Group expiry | Relative/absolute, auto-expiry | **Gap** | Implemented (`GroupGrant.expires_at`, sync on login/command) |
| Restrict who can add/remove a group | `addgroups`/`removegroups` | **Gap** | Implemented: administrators manage ordinary groups; bureaucrats manage privileged groups |
| Self-rights restrictions | Cannot change own rights without the right config | **Gap** | Self-change refused |
| User rights log | `Special:Log/rights` | **Gap** | Operation log event `user.rights_changed` |
| Autoconfirmed thresholds | Age + edit count | **Gap** | Implemented (site-configurable) |
| Autopatrol | `autopatrol` right | **Gap** | Implemented (`core.autopatrol_revision`) |
| Patrol edits | `patrol` right, `!` marker | **Gap** | Implemented (`core.patrol_revision`) |
| Rate limits for new users | `$wgRateLimits` | Throttling only (DRF) | **Gap** |
| Permission errors | User-friendly block/protect messages | JSON/403 | Basic HTML messages; richer messages are a **Gap** |

## 7. Blocking

| Feature | MediaWiki | Djanki before | After |
| --- | --- | --- | --- |
| Block user / IP / range | Sitewide, partial, ID | Services + API; no UI | `Special:Block` + `Special:Unblock` |
| Expiry | Presets and free text | Service accepts datetime | Form with datetime + presets |
| Reason | Required/optional | Implemented | Implemented |
| Autoblock | Last used IP + subsequent | Implemented (last used IP only) | Implemented; subsequent-IP autoblock remains a **Gap** |
| Account creation block | `nocreate` | Model field; registration did not enforce | Enforced for account creation |
| Email block | `noemail` | **Gap** | Implemented (`Block.noemail`, default on) |
| Talk-page edit block | `allowusertalk` | **Gap** | Implemented (own `User talk:` page only) |
| Partial blocks | Pages/namespaces/actions | **Gap** (soft IP blocks only) | Soft IP blocks implemented; page/namespace/action partial blocks remain a **Gap** |
| Hide user | `hideuser` | **Gap** | Implemented (`user.hide_user`, redacted listings/logs) |
| Block list | `Special:BlockList`, filters | Listing | Listing + restriction badges + unblock links |
| Block log | `Special:Log/block` | Operation log filter | Operation log filter (hidden targets redacted) |
| Unblock | `Special:Unblock` | Service + API | Form, target or `#id` |
| Block ID lookup | `#123` | **Gap** | Implemented (REST, MediaWiki, browser) |

## 8. Logs and moderation

| Feature | Djanki before | After |
| --- | --- | --- |
| Unified operation log | Implemented | Implemented |
| Dedicated log types (`delete`, `protect`, `block`, `rights`, `upload`, `move`) | Filter by event only | Implemented: `/special/log/<type>/` with target/performer/day filters, plus the protection log |
| Log search by performer/target/time | Target/time filters | Target/time/event filters |
| Revision patrol log | **Gap** | Implemented at `/special/log/patrol/` |
| Abuse filter / spam blacklist | Out of scope | Out of scope |
| CheckUser | Out of scope (privacy subsystem) | Out of scope |

## 9. API and compatibility

| Surface | Djanki |
| --- | --- |
| REST `/api/v1/` | Implemented for pages, revisions, files, categories, blocks, watches, operations, search |
| User rights REST | **Gap** → implemented |
| Preferences REST | **Gap** → implemented |
| Contributions REST | **Gap** → implemented |
| MediaWiki `meta=userinfo` | Basic id/name/groups; rights and options are gaps → implemented |
| MediaWiki `action=options` | **Gap** → implemented |
| MediaWiki `action=userrights` | **Gap** → implemented |
| MediaWiki `list=usercontribs` | **Gap** → implemented |
| MediaWiki `list=blocks` | **Gap** → implemented |
| MediaWiki `list=allusers` | Implemented; group/prefix filters added |
| MediaWiki `action=block` / `unblock` | **Gap** (REST block endpoints only) → implemented |
| MediaWiki `action=patrol` | **Gap** → implemented |
| OpenAPI schema | Implemented |

## 10. Special pages

MediaWiki core's user-facing special pages and Djanki's coverage:

| MediaWiki page | Djanki |
| --- | --- |
| `Special:RecentChanges` | `/recent-changes/` (now filtered) |
| `Special:RecentChangesLinked` | Related-changes listing exists |
| `Special:Watchlist` | `/watchlist/` |
| `Special:Preferences` | `/preferences/` |
| `Special:CreateAccount` / `UserLogin` / `UserLogout` | `/register/`, `/login/`, `/logout/` |
| `Special:PasswordReset` | `/password-reset/` |
| `Special:ChangePassword` | Preferences section |
| `Special:ConfirmEmail` | `/confirm-email/<token>/` |
| `Special:EmailUser` | `/user/<name>/email` |
| `Special:Contributions` | `/contributions/<name>` |
| `Special:UserRights` | `/special/user-rights/` |
| `Special:ListGroupRights` | `/special/group-rights/` |
| `Special:ListUsers` | `/special/users/` |
| `Special:ActiveUsers` | `/special/active-users/` |
| `Special:Block` / `Unblock` / `BlockList` | `/special/block/`, `/special/unblock/`, `/special/blocks/` |
| `Special:Log` | `/special/log/` and `/special/log/<type>/` |
| `Special:ListFiles`, `NewFiles`, `UnusedFiles`, etc. | `/special/files/`, `/special/new-files/`, ... |
| `Special:WhatLinksHere`, `WantedPages`, ... | `/special/what-links-here/`, ... |
| `Special:Random`, `Statistics`, `Version`, `AllPages`, ... | Implemented |
| `Special:Upload` | `/upload/` |
| `Special:BotPasswords` | API only |
| `Special:CentralAuth`, `GlobalBlockList`, `OAuth`, `Two-factor`, `Gadgets` | Out of scope |

## 11. Priority recommendations

The module delivered with this survey implements the following, in priority order:

1. **User and rights management** — `Special:UserRights`, group metadata, expiry,
   audit log, API, autoconfirmed promotion, autopatrol/patrol.
2. **Account self-service** — preferences, password change/reset, email confirmation,
   email-to-user, registration honouring `no-create`.
3. **Blocking UI** — block, unblock and block-list actions with expiry and reasons.
4. **Identity links** — user pages, contributions/profile pages, user links in recent
   changes and history.
5. **Recent changes completion** — filters, byte deltas, diff/hist, flags, watch
   emphasis, user/contributions links, feeds, "since last visit".
6. **API compatibility** — rights, preferences, contributions, userinfo options,
   blocks and patrol.

Still deferred, and deliberately documented rather than half-built:

- Log rows interleaved into recent changes.
- Grouped/enhanced recent changes, live updates and saved filters.
- Watchlist email notifications and a notification subsystem.
- Partial blocks, `noemail`, talk-page block exceptions, hide-user and block IDs.
- User renaming, 2FA, CentralAuth, Echo, Gadgets, AbuseFilter, CheckUser.
- `mw.html`, sanitized raw HTML (render-v2) and full parser parity remain as recorded
  in `docs/todo.md`.

## 12. Sources

- <https://www.mediawiki.org/wiki/Help:Recent_changes>
- <https://www.mediawiki.org/wiki/Help:Preferences>
- <https://www.mediawiki.org/wiki/Help:User_rights>
- <https://www.mediawiki.org/wiki/Help:Blocking_users>
- <https://www.mediawiki.org/wiki/Help:Watchlist>
- <https://www.mediawiki.org/wiki/Help:Reset_password>
- <https://www.mediawiki.org/wiki/Help:Email_confirmation>
- <https://www.mediawiki.org/wiki/Manual:Autoconfirmed>
