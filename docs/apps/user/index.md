# User App

`apps/user` owns the custom user model, groups and permission seeding. See
[ADR 0005](../../arch/decisions/0005-permission-ownership-and-object-checks.md).

## WikiUser

`WikiUser(AbstractUser)` adds:

- `phone`, `real_name`
- `email_confirmed_at` (null until an address is confirmed)
- `is_deleted`, `last_used_ip`
- `is_currently_blocked` property
- `BotCredential` records, hashed passwords, expiry/revocation state and last use
- `UserPreferences` (one-to-one), `UserTOTP` (one-to-one optional second factor),
  `GroupGrant` and `ProtectionExpiryNotice` records

Block state is not stored on the user. It lives in the append-only `Block` model and
is derived through `Block.active_for(user)`.

A soft-deleted account (`is_deleted=True`) is disabled everywhere.
`apps.user.backends.WikiUserBackend` rejects new logins and discards existing
sessions, `ApiTokenAuthentication` rejects stored API tokens, and every
permission check denies the account. Deactivating an account therefore does not
also require flipping `is_active`.

## Preferences

`UserPreferences` stores typed options rather than a JSON blob:

- profile: `signature` (`real_name` stays on `WikiUser`)
- interface: `language`, `text_direction`, `timezone`
- email: `email_allow`, `email_allow_new_users`
- watchlist: `watch_on_edit`, `watch_on_create`, `watchlist_days`,
  `watchlist_limit`, `watchlist_hide_minor`, `watchlist_hide_bots`,
  `watchlist_email`, `watchlist_last_visit` (the "since last visit" watermark)
  and `watchlist_feed_token_hash` (SHA-256 digest of the private feed token)
- recent changes: `rc_days`, `rc_limit`, `rc_hide_minor`, `rc_hide_bots`,
  `rc_hide_anons`, `rc_hide_patrolled`, `rc_hide_myself`, `rc_last_visit`

`apps.user.services.preferences` exposes `get_preferences(user)` (lazy creation),
`update_preferences(user, **fields)`, `recent_changes_defaults(user)`,
`watchlist_defaults(user)`, `touch_recent_changes_visit(user)` and
`touch_watchlist_visit(user)`. Unknown fields are
ignored; invalid languages, timezones and out-of-range values raise
`InvalidPreferences`. Language and timezone are copied into the session at login and
on save, so `LocaleMiddleware` and `UserTimezoneMiddleware` read the session instead
of issuing a query per request. `touch_watchlist_visit` creates the preference row
when needed and returns the watermark it stored, so the browser can mark the
watchlist seen without a prior preferences visit.

`RecentChangesBookmark` stores a named recent-changes filter for one user:
`query` (the allow-listed URL-encoded filter string), an optional
`highlight_field` / `highlight_pattern` / `highlight_css_class` rule, and a unique
`(user, name)` constraint. `apps.user.services.preferences` owns the CRUD
(`list_recent_changes_bookmarks`, `get_recent_changes_bookmark`,
`save_recent_changes_bookmark`, `delete_recent_changes_bookmark`) and validates the
query allow-list and CSS class with `InvalidPreferences`. Bookmarks are owner-scoped
and are not part of the typed `UserPreferences` row; see
[ADR 0067](../../arch/decisions/0067-recent-changes-filters-and-bookmarks.md).

`InvalidPreferences`. Language, text direction and timezone are copied into the
session at login and on save, so `LocaleMiddleware`, the web shell and
`UserTimezoneMiddleware` read the session instead of issuing a query per request.
`text_direction` is empty (follow the language), `ltr` or `rtl`; it is exposed as
the `dir` attribute by `apps.webui.context_processors.page_meta`. See
[ADR 0072](../../arch/decisions/0072-rtl-layout.md).

## User rights and grants

`GroupGrant` is append-only grant history:

- `user`, `group`, `granted_by` / `granted_by_name`, `granted_at`, `expires_at`,
  `reason`
- revocation: `revoked_at`, `revoked_by` / `revoked_by_name`, `revoke_reason`

A grant is active when it is not revoked and has not expired.
`apps.user.services.rights` owns the write path:

| Function | Behaviour |
| --- | --- |
| `grant_group` | Creates or updates an active grant and adds membership |
| `revoke_group` | Revokes active grants and removes membership |
| `change_user_groups` | Audited add/remove with reason and optional expiry; requires `user.change_user_rights`; self-changes are allowed for groups the actor can manage (privileged groups still need a bureaucrat) and removing the last bureaucrat is refused |
| `sync_user_groups` | Adds active grants, removes expired/revoked grant groups, leaves externally assigned groups alone |
| `expire_group_grants` | Re-syncs every user with a just-expired grant |
| `sync_expired_grants` | Per-request expiry sync for one user (middleware + token/bot/OAuth authenticators) |
| `user_rights_state` | Groups, implicit groups, active grants and permissions |
| `assignable_group_options` | Metadata for the groups `Special:UserRights` may change |

`GroupGrant` history is exposed by `Special:UserRights`; every change writes a
`user.rights_changed` operation-log row. Expiry is applied on the next
authenticated request (`ExpiredGroupGrantMiddleware`, plus the token/bot/OAuth
authenticators), at login and at the next rights change, so a temporary grant
never outlives its deadline inside a long-lived session; `manage.py
sync_user_rights` remains as a sweep for idle accounts.

`GROUP_METADATA` labels and describes every seeded group. `*`, `user` and
`autoconfirmed` are implicit and cannot be assigned through the service.

## Renaming accounts

`apps.user.services.rename.rename_user` is the Renameuser equivalent (ADR 0042).
It requires `user.change_user_rights` (bureaucrat or superuser), runs atomically and
renames the `WikiUser` row in place without changing its primary key, credentials,
groups, blocks or sessions. The new name goes through
`accounts.validate_username`, the same trimmed/length/case-insensitive uniqueness
rules that registration uses, and must differ from the current name.

The service rewrites the denormalized display names that identify the account as
actor or target: `Revision.author_name`/`patrolled_by_name`,
`OperationLog.actor_name` and user-target `target_title`,
`Block.blocked_by_name`/`unblocked_by_name`,
`GroupGrant.granted_by_name`/`revoked_by_name`,
`PageProtection.set_by_name`, `ProtectionLog.changed_by_name`,
`ParagraphLock.holder_name`, `MergeProposal.proposer_name`,
`MergeProposalItem.decided_name`, `ChangeTag.defined_by_name`,
`RevisionTag.applied_by_name` and the private `AuthEvent.username` label. Foreign
keys need no change. Page content, edit summaries and other free-text history are
never rewritten.

With `move_pages=True`, `User:<old>` and `User talk:<old>` are moved to the new name
through `move_page` without a redirect. Missing pages are skipped; deleted,
redirect, occupied-target and not-movable pages are reported in
`RenameResult.skipped_pages` while the account rename still succeeds. Every rename
writes a `user.renamed` operation-log row with the old/new names and page summary.

| Function | Behaviour |
| --- | --- |
| `rename_user` | Atomic rename with shared username validation and snapshot updates |
| `RenameResult` | Renamed user, old/new names, moved and skipped page titles |

## Autoconfirmed promotion

`apps.user.services.autoconfirm.maybe_autoconfirm(user)` promotes an account when both
`SiteConfig.autoconfirm_age_days` and `SiteConfig.autoconfirm_edit_count` are met. It
is idempotent and never demotes. The `page.created`/`page.edited` hooks registered by
`UserConfig.ready()` call it after the revision exists, and the login signal calls it
for accounts that qualify by age alone.

## Email

`apps.user.services.email` implements MediaWiki's optional email features:

- `send_email_confirmation` / `confirm_email` — a signed, three-day token carries the
  pending address; the stored address changes only when the link is opened.
- `send_password_reset` — the view supplies a `default_token_generator` URL.
- `send_user_email` — requires `user.send_email`, a confirmed sender address, and a
  recipient who has not opted out; the site address hides both mailboxes.
- `email_available` — `SiteConfig.email_enabled` plus a non-dummy Django backend.

Every outbound message passes the `email.send` filter through
`filter_email_envelope()`, with `kind` one of `confirmation`, `password_reset`,
`new_device`, `protection_expiry`, `watchlist_change` or `user`. A listener may rewrite the
recipients, subject, body, sender, `reply_to` or headers; an empty recipient list
suppresses delivery; raising `HookVeto` blocks it and surfaces as
`EmailUnavailable`. See [hooks-v1](../../contracts/hooks-v1.md).

Configuration lives in `config/settings/base.py`: the console backend is the default
(so a local wiki can exercise the flows), and production uses SMTP when
`DJANKI_EMAIL_HOST` is set. Tests use the locmem backend through an autouse fixture.

## Protection expiry notifications

`user.ProtectionExpiryNotice` records one successful notice per
`(protection, kind, expires_at, user)`. `kind` is `soon` or `expired`; `expires_at`
snapshots the protection expiry at send time, so changing the date produces a new
notice; `sent_at` records delivery. Both foreign keys cascade.

`apps.user.services.protection_notifications.notify_protection_expiry()` scans
non-null `PageProtection.expires_at` rows and classifies them as `expired`
(`expires_at <= now`) or `soon` (`now < expires_at <= now + warning_days`). It skips
soft-deleted or suppressed pages (including a suppressed current revision) and
`open` levels. Recipients are the protector (`set_by`) plus
the page's watchers; each must be active, not deleted, have a confirmed address and
not have `UserPreferences.email_allow=False` (a missing row means allowed). When
email is unavailable every candidate is counted as skipped. Delivery failures are
logged and counted as failed without a dedupe row, so a later run retries. The
dedupe insert runs in its own savepoint; if a concurrent sweep already recorded the
same notice, the replay is counted as skipped rather than sent.

`manage.py notify_protection_expiry [--days N]` is the cron entry point and prints
`sent=… skipped=… failed=…`. `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS` (default 7)
sets the warning window and also drives the protection-log `soon` filter. Messages
link to the page and to `/special/protection-log/` through `DJANKI_SITE_URL`.
`send_protection_expiry_email()` formats one message; the sweep owns eligibility and
deduplication.

## Browser routes

| Route | Behaviour |
| --- | --- |
| `GET/POST /preferences/` | Sections: profile, recent-changes, watchlist, email, password, security, sessions, tokens |
| `GET/POST /password-reset/` | Request a reset link; always reports success |
| `GET/POST /password-reset/<uidb64>/<token>/` | Set a new password |
| `GET /confirm-email/<token>` | Confirm a pending address |
| `GET /contributions/<username>` | Profile and paginated revisions; also accepts an IP |
| `GET /user/<name>` / `/user/<name>/talk` | Redirect to the `User:`/`User talk:` page |
| `GET/POST /user/<name>/email` | Wiki-mediated email (`user.send_email`) |
| `GET/POST /special/user-rights/` | Load an account and change groups (`user.change_user_rights`) |
| `GET/POST /special/rename-user/` | Rename an account and optionally move its user pages (`user.change_user_rights`) |
| `GET /special/group-rights/` | Group × permission matrix |
| `GET/POST /special/block/` | Place a block (`user.block_user`) with email/talk/hide options |
| `GET/POST /special/unblock/` | Lift blocks by target or `#123` block id (`user.unblock_user`) |
| `GET/POST /special/bot-passwords/` | Owner-scoped bot-password management; creation needs `user.bot`, listing/revocation do not |

## API

| Method | Route |
| --- | --- |
| GET | `/api/v1/users/{id}/` |
| GET/POST | `/api/v1/users/{id}/rights/` |
| POST | `/api/v1/users/{id}/rename` |
| GET/PATCH | `/api/v1/users/me/preferences/` |
| GET | `/api/v1/users/{id}/contributions/` |
| GET | `/api/v1/groups/` |
| POST | `/api/v1/revisions/{lookup}/patrol` |

The MediaWiki adapter exposes `meta=userinfo` (rights, options, edit count,
registration, email), `action=options`, `action=userrights`, `action=block`,
`action=unblock`, `action=patrol`, `list=usercontribs` and `list=blocks`; `list=allusers`
accepts `augroup`/`auprefix`/`auprop`, and `list=recentchanges` accepts
`rchide`/`rcshow`/`rcnamespace`/`rcuser`. Partial blocks use the pipe/comma-separated
`actionrestrictions`, `pagerestrictions` and `namespacerestrictions` parameters on
`action=block`; `list=blocks` returns the grouped arrays.

## Blocks

`Block` stores:

- `target`, `blocked_by` / `blocked_by_name`, `reason`
- optional `target_ip` or `target_range` for IP/range blocks
- `start_at`, `expires_at` (`None` = indefinite)
- lift fields: `unblocked_at`, `unblocked_by` / name, `unblock_reason`
- `autoblock`, `autoblock_source`, `soft`, `no_create`, `is_deleted`, `created_at`
- `noemail` (default `True`), `allow_usertalk` (default `False`),
  `hide_user` (default `False`)
- reverse relation `restrictions` (`BlockRestriction`)

`BlockRestriction` has `block` (CASCADE), `kind` (`action`/`page`/`namespace`) and
`value` (action name, normalized page-title key, or namespace id as text), unique on
`(block, kind, value)` and ordered by `kind`/`value`. A block with **zero** rows is
sitewide; one or more rows make it partial. There is no boolean partial flag, so the
rows remain the single source of truth. `Block.is_partial`,
`Block.restriction_summary` and `Block.restriction_values()` expose them to read paths
(see [ADR 0035](../../arch/decisions/0035-partial-blocks.md)).

A block is active when it is not lifted/deleted, has started and has not expired.
`block_user()` and `block_ip()` create a new history row; `unblock_user()` lifts every
active block and returns the count. `unblock_block(block_id=...)` lifts exactly one row
plus its derived autoblocks. All three require `user.block_user` /
`user.unblock_user`. Blocking yourself, blocking a deleted user, or setting a past
expiry raises `InvalidBlock`; a missing block id raises `BlockNotFound`.

`block_user()`/`block_ip()` accept
`restrictions: Sequence[dict | tuple] | None`. Each item is `{"kind", "value"}` or a
`(kind, value)` pair. Normalization is shared by every surface:

- `action`: `edit`, `create`, `move`, `delete`, `upload` or `email`
  (`BLOCKABLE_ACTIONS`); `read` cannot be restricted.
- `page`: `normalize_title(value).key`, namespace-prefix aware.
- `namespace`: a known registry id, or a configured namespace name.

`None` means sitewide. A supplied empty sequence, an unknown kind/action/namespace, an
invalid title, a duplicate pair, or a missing member raises `InvalidBlock` and writes
nothing. `hide_user` cannot be combined with partial restrictions; `noemail` and
`allow_usertalk` can. Autoblocks derived from a partial user block inherit the same
restrictions, and the operation-log `details` records them.

Evaluation is action-aware (`apps.core.permissions.block_restriction`) and prefetches
active blocks plus restrictions once per check. Reads stay allowed. A sitewide block
(the legacy path) denies every non-read action; a partial block denies only matching
`action` restrictions, `page` restrictions for the page's canonical title key, and
`namespace` restrictions for `page.namespace`. Multiple partial blocks union their
restrictions, and any sitewide row overrides partial ones. On the creation path
(`page=None` with `title`/`namespace`/`title_key` from `create_page()`), `edit` is
treated as creation, so an `edit` or `create` action restriction and page/namespace
restrictions apply to the intended title. `send_email` is denied by `noemail` or an
`email` action restriction. Editing the target's own `User talk:` page remains exempt
when **every** active block sets `allow_usertalk`; the exemption never grants
creation/move/delete of other pages or edits to another user's talk page. The
talk-page match uses the page's canonical binding key (namespace `3` plus normalized
title), not a re-parsed display title.

`hide_user=True` requires `user.hide_user` (seeded to `suppress`) and redacts the
username from operation-log rows and every block read path through
`Block.display_target_for(user)`. The target itself and holders of `user.hide_user`
still see the username. `allow_usertalk` and `hide_user` are account-only; IP/range
blocks record `noemail` for parity but reject the account-only flags.

Authenticated session and token requests update `WikiUser.last_used_ip` from
`REMOTE_ADDR`. A user block with `autoblock=True` derives linked, soft IP blocks
for every address the account was recently observed using, not only the most
recent one. `apps.user.services.blocks.recent_ips_for_user()` reads
`WikiUser.last_used_ip`, the private `AuthEvent` audit rows and the private
`UserSession` projection, keeping the first distinct valid addresses in newest
order. `derive_autoblocks_for_source()` writes one soft row per address with
`autoblock_source` pointing at the source block, inheriting its reason, expiry,
`no_create`, `noemail` and partial restrictions. Lifting the source lifts every
derived row, and an inactive or expired source creates nothing.

The lookback and count are bounded by `DJANKI_AUTOBLOCK_LOOKBACK_HOURS`
(default 24) and `DJANKI_AUTOBLOCK_MAX_IPS` (default 5, hard ceiling 50); both
settings treat `0` as disabled. Only blocks that explicitly set `autoblock=True`
create IP rows, so a normal block never touches an address even when history is
available. This is also the shared-address safeguard: a moderator requesting an
autoblock accepts that other users of that address may be caught by the soft
row, while an ordinary block never does.

`BlockedIpMiddleware` maintains subsequent-IP autoblocks. It calls
`WikiUser.record_last_used_ip()` on every authenticated request; only when the
address actually changes does it call `maintain_autoblocks()`, which reuses
active rows, creates missing ones for active autoblock sources and considers
the current address first. A source account is never rejected by its own derived
row (the user-targeted block already explains its state); other callers from the
same address still see the soft IP block. Derived rows expire with the source
and are lifted with it, and no new model or migration is involved.

Restriction-free IP/range blocks continue to reject anonymous traffic on all
methods. A partial IP block never denies safe methods and denies an unsafe method
only when it names a write action; anonymous page/namespace enforcement remains a
middleware limitation documented in ADR 0035. Browser routes render the shared
permission/block error page for an IP block, while `/api/`, `/internal/` and
JSON callers keep the `ip_blocked` envelope (ADR 0071).

Autoblock reads are deliberately private. `AuthEvent` already stores IP
addresses for throttling and device activity, and `UserSession` already stores
the last observed address for session management; the autoblock feature adds no
new persistence. Retention follows those existing rows, and the bounded lookback
and count limit how much history a block placement can expose. Derived `Block`
rows name the IP address and are visible on the ordinary block surfaces to
callers with block rights, exactly like a manually placed IP block; they do not
copy user agents, session keys or other device metadata.

API:

- `POST /api/v1/users/{id}/block`
- `POST /api/v1/users/{id}/unblock`
- `GET /api/v1/users/{id}/blocks/`
- `POST /api/v1/blocks/{id}/lift/`
- `POST /api/v1/bot-credentials/` issues one generated secret to a bot-enabled user
- `DELETE /api/v1/bot-credentials/{credential_uuid}/` revokes a secret

Block create/list responses expose `noemail`, `allow_usertalk` and `hide_user`.
Hidden targets are returned as `(hidden)`/`null` unless the caller is the target or
holds `user.hide_user`. `POST /blocks/{id}/lift/` returns
`{"unblocked": N, "block_id": id}`; a missing id is `404 block_not_found`, an inactive
row is `400 invalid_block`, and the caller needs `user.unblock_user`.

Bot passwords are sent as `Authorization: Bot <credential-uuid>:<secret>`. The
secret is generated server-side, displayed only in the creation response, and stored
only as a Django password hash. Credential management requires
`user.change_user_rights`; the target user must hold `user.bot`.

`Special:UserRights` presents one checked set of assignable groups. Saving compares
the checked set with the current membership and sends the difference to
`change_user_groups`; there are no separate add/remove lists.

OAuth2 access tokens use RFC 7662-style introspection. Configure
`DJANKI_OAUTH2_INTROSPECTION_URL`, `DJANKI_OAUTH2_CLIENT_ID`, and
`DJANKI_OAUTH2_CLIENT_SECRET` together. Production settings require an HTTPS
introspection URL; only active tokens mapped by `username` or `preferred_username`
to an existing, active Djanki account authenticate. Local Djanki permissions remain
authoritative after authentication.

The old inline fields (`is_blocked`, `block_page`, `block_date_start`,
`block_date_end`) were removed.

## Permission ownership

| Model | Permissions |
| --- | --- |
| `core.SiteConfig` | `read`, `edit_interface`, `edit_content_model`, `import_data`, `export_data`, `run_maintenance` |
| `core.Page` | `edit_page`, `move_page`, `protect_page`, `suppress_page` |
| `file.File` | `upload_file`, `move_file` (gates file renames), plus Django's built-in `delete_file` |
| `user.WikiUser` | `block_user`, `unblock_user`, `hide_user`, `change_user_rights`, `send_email`, `bot` |
| `core.ChangeTag` | `manage_change_tags`, `apply_change_tags` |

Django also creates the standard `add_*`, `change_*`, `delete_*`, `view_*`
permissions. Page deletion uses the built-in `core.delete_page`. `core.ChangeTag`
owns `manage_change_tags` (define/activate tags) and `apply_change_tags` (tag a
revision or operation); sysops hold both, while `user`, `autoconfirmed` and `bot`
hold only the apply right.

## Groups

`apps/user/groups.py` defines:

| Group | Permissions |
| --- | --- |
| `user` | read, edit, move, apply_change_tags |
| `autoconfirmed` | user + send_email, upload_file |
| `sysop` | read, edit, move, delete, protect, patrol, autopatrol, import, export, block, unblock, change_user_rights, rollback, manage_change_tags, apply_change_tags |
| `interface-admin` | read, edit, move, edit_interface, edit_content_model |
| `bot` | read, edit, autopatrol, apply_change_tags, bot |
| `suppress` | read, suppress_page, hide_user |
| `bureaucrat` | read, change_user_rights |

Groups are seeded by a `post_migrate` receiver and can be rerun with:

```bash
uv run python manage.py seed_groups
```

### Who may change which group

- **Administrators** (`sysop`) can grant and revoke ordinary groups (currently
  `bot`).
- **Bureaucrats** can grant and revoke every assignable group, including
  `sysop`, `bureaucrat`, `interface-admin` and `suppress`.
- The first live account on an empty wiki becomes a bureaucrat automatically, so a
  fresh wiki is never locked out. An existing wiki with users but no bureaucrat is
  repaired with `manage.py bootstrap_bureaucrat`.
- Maintenance grants are attributed to the inactive `Maintenance script` account;
  default content would be attributed to `MediaWiki default`. Create both with
  `manage.py ensure_system_users`.

See [maintenance scripts](../../development/maintenance.md) for the command-line
equivalents of MediaWiki's `createAndPromote.php` and the bootstrap commands.

Seeding is idempotent and replaces each group's permission set, so stale assignments
are removed.

Self-service registration (`register_user`) adds every new account to the `user`
group inside the same transaction, so it can read and edit immediately. Accounts
created through the admin, shell or another service start with no group unless one
is assigned explicitly.

## Object-level checks

`apps/core/permissions.py` provides `can(user, action, page=None)` and `require(...)`.
They combine:

- the global Django permission;
- account state (anonymous, inactive, deleted, currently blocked);
- page protection level (`open`, `autoconfirmed`, `sysop`);
- deleted/suppressed page visibility;
- `SiteConfig.anonymous_read` for anonymous reads.

Write services call `require()`. API permission classes call `can()` for early
rejection; the service check remains authoritative.

## Tests

```bash
uv run pytest apps/user/tests -q
```

Tests cover group seeding/idempotency, block/unblock, expiry, self-block rejection,
permissions, preference validation, grant/revoke/expiry/sync, account renaming
(permission, validation, snapshots, pages and REST/web parity), autoconfirmed
promotion, `no-create` registration, the email flows, and protection-expiry notices
(soon/expired windows, recipient gating, dedupe, cascades, disabled mail and failed
delivery). Watchlist notifications are covered in the section above; watch expiry,
renewal, raw add/remove/clear, inactive-read behaviour, the "since last visit"
watermark, hashed feed-token issue/revoke/lookup and linked-page watching are
covered by `apps/user/tests/test_watchlist.py`.


## Watchlist

`user.Watch` stores one row per `(user, page)`. A row has a nullable `expires_at`:
`None` means the watch never expires, and an expired row is kept but treated as
inactive by every read path. A later watch reuses the same row (preserving
`created_at`) instead of inserting a duplicate. See
[ADR 0046](../../arch/decisions/0046-watchlist-raw-edit-and-expiry.md).

`apps.user.services.watchlist` owns the write path, each function inside
`transaction.atomic()`:

| Function | Behaviour |
| --- | --- |
| `watch_page` / `toggle_watch` | Add or toggle a page, optionally with `expires_at`; `None` means permanent |
| `unwatch_page` | Delete the caller's row |
| `is_watching` | Active-only check; expired rows count as not watching |
| `watchlist_pages` / `watchlist_entries` | Visible, unexpired pages (or `Watch` rows) newest first |
| `watch_expiry_for` | `page_id -> expires_at` map for one caller |
| `set_watchlist_expiry` | Set/clear one watch's expiry; rejects past values (`InvalidWatchExpiry`) and missing rows (`WatchNotFound`) |
| `renew_watchlist` | Extend one watch to `now + days` and return the expiry |
| `clear_watchlist` | Delete every watch row for the caller and return the count |
| `edit_raw_watchlist` | Atomic bulk add/remove by title, reporting `added`/`removed`/`unchanged`/`invalid` per line; each invalid entry also carries the normalized title when one was produced |
| `watch_linked_pages` | Watch every existing readable page linked from a source page through active `LinkBinding` rows |
| `issue_watchlist_feed_token` | Generate a private feed token, store only its SHA-256 digest, and return the token once |
| `revoke_watchlist_feed_token` | Clear the stored digest and return whether a token existed |
| `watchlist_feed_user` | Resolve a presented token to an active, non-deleted owner (or `None`) |
| `watchlist_feed_token_hash` | Deterministic SHA-256 digest used for storage and lookup |
| `unexpired_watch_q` | Shared `Q` predicate (`expires_at IS NULL OR > now`) used by every read path |

Expiry is evaluated at read time, so no cron job is needed to expire watches.
The predicate is applied by the watchlist listing, the watchlist email sweep,
protection-expiry recipients and recent-change watch emphasis. Raw editing
normalizes each `Namespace:Title` line with the same title rules as every other
surface, resolves the active `TitleBinding` and checks read permission; a title
with no existing page is reported as a per-line failure rather than aborting the
batch. Watching requires an existing `Page` (unlike MediaWiki, which can watch a
title before creation).

`apps.core.selectors.watcher_count(page)` counts unexpired rows through the same
`unexpired_watch_q()` predicate. It is used by `/special/page-info/`, the REST
page detail `watchers` field and MediaWiki `prop=info&inprop=watchers`; only the
count is exposed, never watcher identities, and the caller must already hold
read access to the page. See
[ADR 0070](../../arch/decisions/0070-watcher-counts-history-sizes-and-contribution-filters.md).

- REST: `POST/DELETE /api/v1/pages/{id}/watch`, `GET /api/v1/watchlist/`
  (responses include `expires_at`).
- MediaWiki: `action=watch` (with optional `expiry` and `unwatch=true`) and
  `list=watchlist`.
- Web UI: a Watch/Unwatch button on pages, `/watchlist/`,
  `/watchlist/pages/` expiry controls, `/watchlist/raw/` bulk editing and a
  "Clear watchlist" action.

### Changes since last visit

`UserPreferences.watchlist_last_visit` is the per-account watermark for
`/watchlist/?since=last`. `POST /watchlist/` with `action=seen` calls
`touch_watchlist_visit` and advances it to the current instant; opening the list
never advances it. When the watermark exists, `/watchlist/` renders a
"Since my last visit" toggle (and returns to the full window with "All changes"),
marks newer rows as unread, and `since=last` filters `created_at > watermark`
instead of the day window. The first visit has no watermark, so the toggle is
hidden until the reader marks the list seen.

### Private watchlist feed

`GET /watchlist/feed/<token>/` is an RSS feed authenticated only by a bearer
token in the path. `issue_watchlist_feed_token` creates 32 random bytes encoded
with `secrets.token_urlsafe` and stores only
`SHA-256(token)` in `watchlist_feed_token_hash`; the URL is shown once with
`Cache-Control: no-store`. `watchlist_feed_user` resolves the digest to an
active, non-deleted account, so a revoked token, a deleted owner or an inactive
owner returns `404`. Issuing a replacement invalidates the old URL. The feed
reuses `watchlist_pages(user)` (owner read visibility), the owner's
`watchlist_days`, `watchlist_limit`, `watchlist_hide_minor` and
`watchlist_hide_bots`, and always excludes deleted and suppressed revisions.
Comments become item descriptions and each item links to its revision permalink.

## Contributions

`apps.user.services.contributions` is the shared query path for the browser
`/contributions/{username}`, REST `/api/v1/users/{id}/contributions/` and
MediaWiki `list=usercontribs`. `ContributionFilters` carries namespace, change
tag, hide-minor / minor-only, top-revision-only, deleted and inclusive
`start`/`end` bounds; `resolve_contribution_bounds()` turns `year`, `month`
(including the HTML `YYYY-MM` form), `start` and `end` into aware bounds.

Rows always go through `visible_pages()` and the usual suppression rule. The
`deleted` filter lists revision-deleted rows and revisions on soft-deleted
pages, and returns an empty queryset unless the caller holds `core.delete_page`
or `core.suppress_page`. A deleted page's web row falls back to its newest
released title binding because title projection releases the active binding on
delete. The tag filter joins `revision_tags__tag` and de-duplicates with
`DISTINCT`; every other filter is a predicate on the same select, so the listing
keeps its constant query budget.

## Watchlist change notifications

`UserPreferences.watchlist_email` (default `False`) is the notification opt-in; it
is edited with the other watchlist defaults at `/preferences/?section=watchlist`.
`email_allow` still gates all wiki mail, so both switches must be on.

`user.WatchlistNotice` records one successful send per `(user, revision)` with the
page and `sent_at`. The unique constraint is the consumer-side idempotency key and
both foreign keys cascade.

`apps.user.services.watchlist_notifications.notify_watchlist_changes(limit=None)`
reads `revision.created` outbox events oldest first (at most `limit` events per
pass; `None` reads the whole log) and sends one plain-text message per watcher. It
does **not** mark outbox events delivered, so the relay and other consumers keep
receiving them. Expired `Watch` rows are excluded. For each event it loads the
revision and page, excludes the
author, and requires the watcher to be active, not deleted, have a confirmed
address, `email_allow=True` and `watchlist_email=True`; a missing preference row
is not eligible. Deleted/suppressed pages and suppressed revisions are skipped
entirely so no title, editor or summary leaks. When email is unavailable every
candidate is counted as skipped without a notice.

Dedupe and delivery are one transaction per watcher: the notice is inserted and
the message sent inside `transaction.atomic()`, so a delivery error rolls the
insert back and a later run retries, while the unique constraint stops two
concurrent sweeps from double-sending. The sweep returns `sent`/`skipped`/`failed`
and logs failures. Messages carry the page title, editor, summary, minor/bot
flags, revision permalink and page link, prefixed with `DJANKI_SITE_URL`.
`send_watchlist_change_email()` only formats one message; the sweep owns
eligibility and deduplication.

`manage.py notify_watchlist [--limit N]` is the cron entry point and prints
`sent=… skipped=… failed=…`. Run it after `relay_outbox` or independently; it reads
the same event rows either way.


## Registration and sign-in

`apps.user.services.accounts.register_user` creates an account inside
`transaction.atomic()` and refuses when:

- `SiteConfig.open_registration` is false (registration closed by the site);
- the request IP has reached the configured `register` rate limit
  (`RateLimited`, code `ratelimited`, HTTP 429); see
  [the core rate-limit service](../core/index.md#rate-limits);
- the request IP carries an active block with `no_create=True`;
- the username is empty, longer than 150 characters, matches
  `DJANKI_USERNAME_BLACKLIST` (`UsernameBlacklisted`, code
  `username_blacklisted`), or is already taken (case-insensitive);
- the password is shorter than `MIN_PASSWORD_LENGTH` (8).

The service never starts a session. The browser views in
`apps.webui.views.accounts` authenticate afterwards:

| Route | Behaviour |
| --- | --- |
| `GET/POST /login/` | Renders `LoginForm`, authenticates, and redirects to a safe `next` (off-host targets are ignored) or `/`. An account with a confirmed TOTP factor gets a second code form before any session is created. |
| `POST /logout/` | Ends the session; GET returns 405 so a link cannot sign a reader out. |
| `GET/POST /register/` | Renders `RegisterForm`, calls `register_user`, then signs the new account in. A closed site renders the page with an explanation and creates nothing. A rate-limited request re-renders the form with the friendly `ratelimited` message. |

Email is optional. Registration, sign-in, editing and rights management work without
a mail backend; confirmation, password reset and user-to-user email need one. The
registration form is the self-service path, and administrators can still create
accounts through the Django admin.

## Sessions and devices

`UserSession` (`apps/user/models/session.py`) is the device projection; Django's
session store remains authoritative. `apps.user.services.sessions` owns the write path:

| Function | Behaviour |
| --- | --- |
| `begin_session` | Sets the tier (`remember`), expiry, `_us_*` session keys and the projection row; records `auth.login`; optionally notifies a new device |
| `enforce_session_lifecycle` | Runs from `SessionSecurityMiddleware`: adopts legacy sessions, enforces idle/absolute limits, records expiry, and touches `last_seen_at` at most once per `DJANKI_SESSION_TOUCH_SECONDS` |
| `end_session` | Marks the current row revoked and records `auth.logout`; the view then calls `logout()` |
| `revoke_session` / `revoke_all_sessions` | Delete the matching Django session rows and mark the projection; `except_key` keeps the caller's device |
| `rekey_session` / `on_password_changed` | Follow `cycle_key()` after a password change, keep the caller signed in and revoke other devices |
| `list_active_sessions` | Active rows ordered by last activity |
| `enforce_device_limit` | Evicts the least-recently-used other sessions when `DJANKI_MAX_SESSIONS_PER_USER` is non-zero |
| `prune_sessions` | Deletes rows expired or revoked before a cutoff; `manage.py prune_user_sessions` uses 30 days |

Lifetimes: unchecked sign-in is a browser-session cookie with a 12-hour idle and
24-hour absolute limit; remembered sign-in is 30 days idle and 90 days absolute. All
values are configurable (see `config/settings/base.py`). A session created before
tracking was deployed has no `_us_*` keys and is adopted with the default tier on its
next request, so deploying does not sign anyone out.

`/preferences/?section=sessions` lists the owner's devices (device label, IP, signed-in
and last-active times, "This device" chip), offers per-device revoke and "sign out all
other sessions" (optionally revoking API tokens and bot passwords), and shows the last
20 private auth events.

## Two-factor authentication (TOTP)

`user.UserTOTP` is the OATHAuth-equivalent second factor (ADR 0064). One row per
account stores a base32 secret, `confirmed_at`, keyed recovery-code digests,
`last_used_step` and timestamps. A row is created unconfirmed by enrollment and
deleted when the factor is disabled. An unconfirmed row never gates sign-in.

`apps.user.services.totp` is pure standard library and implements RFC 6238:

| Function | Behaviour |
| --- | --- |
| `generate_secret` | 20 random bytes as unpadded base32 |
| `hotp` / `totp_code` | RFC 4226/6238 HMAC-SHA1, configurable digits |
| `verify_code` | Six digits, 30-second steps, ±1 step, constant-time; returns the matched step |
| `provisioning_uri` / `enrollment_uri` | `otpauth://totp/...` URI labelled with username and `SiteConfig.site_name` |
| `generate_recovery_codes` / `hash_recovery_code` | Ten `XXXXX-XXXXX` codes; HMAC-SHA256 digests keyed by `SECRET_KEY` |
| `start_enrollment` | Create or reuse the pending row; refuse a confirmed factor |
| `confirm_enrollment` | Verify one code, store recovery hashes, return plaintext codes once |
| `verify_totp_for_user` | Accept a code once; conditional `last_used_step` update rejects replay |
| `verify_recovery_code` | Consume one matching code; each code works once |
| `verify_second_factor` | TOTP first, then recovery code |
| `disable_totp` | Password + TOTP/recovery code; deletes the row |
| `regenerate_recovery_codes` | Password + current TOTP code; replaces every digest |
| `recovery_codes_remaining` / `has_confirmed_totp` | Read helpers |

`login_view` asks for the password, then stores a five-minute pending record in the
session when `has_confirmed_totp(user)` is true. The pending record contains the
user id, `remember` tier, safe `next`, backend name, issue time, attempt count and a
keyed password-hash fingerprint — never the password, secret or code. It is
discarded after five minutes, five wrong codes, a password change, account
deactivation/deletion or removal of the factor. Each wrong code writes
`auth.login_failed` with `details.stage = "totp"`, so the existing identifier
failure limit also throttles code guesses. `login()` and `begin_session()` run only
after a code is accepted, so no `UserSession` row exists before the second factor.

Recovery codes are normalized for case, spaces and hyphens, compared with
`secrets.compare_digest` and removed one at a time. Disabling accepts a recovery
code; regenerating does not, because the recovery codes are what is being replaced.
The preferences security section shows the pending secret and provisioning URI,
then the plaintext recovery codes exactly once at confirmation or regeneration.
Those direct responses carry `Cache-Control: no-store`; no secret or code is placed
in a redirect, flash message, session or `AuthEvent`.

**At-rest tradeoff.** The TOTP secret is stored as plaintext base32 because the
server must recompute codes; hashing would make the factor unusable. Database files,
replicas and backups must therefore be protected like the password hash column.
Recovery codes are HMAC digests keyed by `SECRET_KEY`, so a database leak alone does
not expose usable codes; rotating `SECRET_KEY` invalidates outstanding recovery
codes while TOTP keeps working. A future KMS/Fernet layer is the intended upgrade.

**Operator recovery.** If an owner loses both the authenticator and every recovery
code, they cannot sign in. An operator with database access removes the account's
row (`UserTOTP.objects.filter(user=...).delete()`) and records the reason out of
band. A password reset does **not** clear the factor. Enrolling does not revoke
existing sessions; owners should "sign out all other sessions" after enabling it.

## API tokens and bot passwords

`apps/user/models/api_token.py` stores one row per token: a 64-hex key, label, expiry,
last-used time, creator IP and revocation state. `apps.user.services.tokens` exposes
`create_api_token`, `revoke_api_token`, `rotate_api_token` and `revoke_all_api_tokens`.
A token for oneself needs no extra right; another account needs
`user.change_user_rights`. `apps.user.authentication.ApiTokenAuthentication` accepts
`Authorization: Token <key>` and rejects expired, revoked and deleted-owner tokens.
Tokens are shown once at creation and are never listed again.

`BotCredential` keeps its hashed secret, expiry and revocation fields. Users holding
`user.bot` can create bot passwords from preferences or `Special:BotPasswords`;
creation needs `user.bot`, while listing and revocation remain available after the
right is removed. Another account still requires `user.change_user_rights`. The
generated secret is shown once on the direct POST response with
`Cache-Control: no-store`. Bot passwords intentionally survive account password
changes.

## Auth events, throttling and notifications

`user.AuthEvent` is a private append-only table (no public API): login/failure/throttle,
logout, session expiry/revocation, password change/reset, token and bot-credential
events. `identifier_hash` is the SHA-256 of the casefolded identifier and is the
throttle key; raw identifiers are stored only as the display label. Writes tolerate a
failing audit store via a savepoint and never block sign-in.

`login_view` refuses further attempts for an identifier after
`DJANKI_LOGIN_FAILURE_LIMIT` failures in `DJANKI_LOGIN_FAILURE_WINDOW_MINUTES` and
returns a generic error. `password_reset_request_view` records every accepted request,
including unknown usernames/addresses, so the page stays indistinguishable; above
`DJANKI_PASSWORD_RESET_HOURLY_LIMIT` it stops sending but renders the same page.
Per-IP throttling remains gateway work.

When `DJANKI_LOGIN_NOTIFY_NEW_DEVICE` is on, a login from an unseen `(device, IP)` pair
emails a confirmed address at most once per hour. Notification failures are logged and
never block sign-in.

## CheckUser events

Successful sign-ins additionally produce a private `checkuser.CheckUserEvent` row
with the request IP, user agent and request id. The `user_logged_in` signal in
`apps/checkuser/signals.py` records it through
`apps.checkuser.services.record_login`; it writes audit state only and never
changes the account. Page, block and rights events are recorded from the shared
`operation` hook, so this app does not add a second domain write path. CheckUser
rows are append-only, retained for `DJANKI_CHECKUSER_RETENTION_DAYS` days
(default 90) and readable only by superusers through `/special/checkuser/`,
which logs every lookup. See [the checkuser app](../checkuser/index.md) and
[ADR 0063](../../arch/decisions/0063-checkuser.md).

## Soft deletion

`apps.user.services.accounts.soft_delete_user` requires `user.change_user_rights`,
rejects self-deletion and is idempotent. In one transaction it sets `is_deleted=True`,
revokes every session, all API tokens and all bot credentials, and records
`auth.account_deleted`. `WikiUserAdmin.soft_delete_selected` calls the same service; the
project does not mount the Django admin URLconf by default.

After verifying the legacy token migration, an operator may drop the old table:

```sql
DROP TABLE authtoken_token;
```

Do not do this from a migration: the `authtoken` migration records remain in
`django_migrations` even though the app is no longer installed.

## Account administration (ADR 0078)

`create_account_by_admin` creates an account for someone else under
`user.change_user_rights`, bypassing closed registration while keeping the
shared username/blacklist and password rules; the actor is recorded as
`auth.account_created_by_admin`. The `/special/account-admin/` page also
soft-deletes accounts and revokes other users' API tokens, bot credentials
and sessions through the existing actor-aware services.
