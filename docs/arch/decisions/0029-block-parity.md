# ADR 0029: Block parity flags, talk-page exception and hidden users

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0008](0008-block-model.md), [ADR 0012](0012-ip-and-range-blocks.md)
- **Plan:** `docs/superpowers/plans/2026-12-13-followups.md` (Workstream B)

## Context

The block model covered sitewide user, IP and range blocks with history, expiry,
autoblocks and a soft (edit-only) IP mode. Three MediaWiki block options were still
missing:

- `noemail` — blocked accounts could not use wiki-mediated email, but the row had no
  way to express that decision, so it could not be relaxed per block;
- `allowusertalk` — every blocked account lost the ability to appeal on its own talk
  page;
- `hideuser` — block logs and listings always exposed the blocked username.

Lifting a block also required naming the target; a moderator inspecting a block row
could not lift exactly that row when several blocks were active, and there was no
numeric block-id route. `Block` rows had no permission gate for hiding, and the
before-action hook contracts (`block.create`/`block.lift`) were declared but not
wired.

## Decision

### One migration, three flags

`apps/user/migrations/0012_block_parity_flags.py` adds:

- `noemail` (`BooleanField`, default **True**). The default preserves the historical
  rule that a sitewide block forbids email for existing rows and for new rows created
  without an explicit decision. Callers that want to keep email available pass
  `noemail=False`.
- `allow_usertalk` (`BooleanField`, default **False**).
- `hide_user` (`BooleanField`, default **False**).

`soft`, `no_create`, history, expiry and autoblock semantics are unchanged. Sitewide
blocks remain the default; there is no partial action/namespace restriction model.

### Action-aware evaluation in `apps/core/permissions.py`

`block_restriction(user, action, page, *, title, namespace, title_key)` returns a
short restriction code or `None`. `can()` keeps the existing read path, then consults
the helper before the normal global/object permission and protection checks:

- reads are never restricted;
- `send_email` is denied only when an active block has `noemail=True`;
- every other action is denied while blocked, except `edit` on the user's own
  `User talk:` page when **every** active block sets `allow_usertalk`. Requiring
  unanimity prevents a stale permissive row from overriding a newer restrictive one.
  The exception grants nothing else: creation of other pages, moves, deletes and other
  users' talk pages stay blocked.

The page's ownership test uses the page's canonical binding key (`namespace ==
USER_TALK` and `normalized_title`) instead of re-parsing a display title. The creation
path passes the already-normalized key through `title_key`, and a synthetic title
whose parsed namespace is not `USER_TALK` is rejected. This closes colon/prefix
trickery such as a `User:`-prefixed value submitted with a `USER_TALK` default.

### Hide user and redaction

`hide_user=True` requires the new `user.hide_user` permission; otherwise the service
raises `InvalidBlock`. The permission is owned by `user.WikiUser` and seeded to the
`suppress` group only (not `sysop`), matching MediaWiki oversight. `MW_RIGHTS` maps
`hideuser` to it.

`Block.display_target_for(user)` is the single read-path helper. It returns
`"(hidden)"` unless the caller is the target, a superuser, or holds `user.hide_user`.
The REST serializer, MediaWiki `list=blocks`, the web UI block/unblock pages and the
special-page block listing all call it (the listing row renderer now receives the
requesting user). Write-time operation-log rows for a hidden block store
`target_title="(hidden)"` and `target_id=None`; the block id, flags and issuer remain
in `details` so privileged reviewers can inspect the `Block` row.

`hide_user` and `allow_usertalk` are account-only. `block_ip()` records `noemail` for
parity but rejects the account-only flags at the API/MediaWiki/web-form boundaries.

### Block-id lift

`unblock_block(block_id=..., unblocked_by=..., reason="")` lifts exactly one active
row and its derived autoblocks, writes the same `user.unblocked` operation event shape
(`details.blocks_lifted`, plus `block_id`) and requires `user.unblock_user`. Missing
rows raise `BlockNotFound` (404); inactive rows raise `InvalidBlock` (400). REST adds
`POST /api/v1/blocks/{id}/lift/`, MediaWiki `action=unblock&id=`, and
`Special:Unblock` accepts `#123`/`123` and `?id=`. All block links in the UI use the
id so a hidden username never enters an unblock URL.

### Typed before-action hooks

`block_user`, `block_ip`, `unblock_user`, `unblock_ip` and `unblock_block` emit
`block.create`/`block.lift` through `apps/core/services/hooks_helpers.py` inside the
service transaction (the lift hooks only when a row will actually change). A
`HookVeto` is translated to `InvalidBlock` at the user-facing service boundary, so
the transaction rolls back and the API returns a domain error rather than a 500. The
existing `emit_operation` after-events are unchanged.

## Consequences

- Existing sites keep "blocked users cannot email" without a data migration decision.
- Talk-page appeals can be enabled per block without weakening other restrictions.
- Hidden usernames are redacted consistently in REST, MediaWiki, the operation log and
  both browser surfaces; the target and oversight holders still see them.
- Moderators can lift one row by id without lifting every active block for the target.
- New hooks let plugins veto a block or lift before any row changes.

## Deferred

Full partial blocks — restricting named actions, pages or namespaces rather than only
sitewide reads/writes/email/talk — remain deferred (Wave 3 candidate, ADR 0035). The
current flags intentionally do not model per-page or per-action restrictions beyond the
own-talk exception.

## Rejected alternatives

- **Default `noemail=False`**: would silently change existing behaviour for history
  rows and ordinary new blocks.
- **Allow the talk exception when any block permits it**: fail-open when an old block
  coexists with a newer restrictive one.
- **Re-parse the page display title**: lets a prefixed title impersonate the user's
  talk page.
- **Hide the username only in the block list**: other read paths would still leak it;
  a single `display_target_for(user)` helper is harder to bypass.
