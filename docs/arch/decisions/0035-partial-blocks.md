# ADR 0035: Partial blocks

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0008](0008-block-model.md), [ADR 0012](0012-ip-and-range-blocks.md),
  [ADR 0029](0029-block-parity.md)

## Context

ADR 0029 added `noemail`, `allow_usertalk` and `hide_user` to sitewide blocks and
explicitly deferred full partial blocks. A sitewide block still denied every
non-read action, so moderators could not sanction a single topic area, a namespace
or one action (for example "no moves" or "no edits to this article") without also
stopping unrelated work.

MediaWiki partial blocks express three kinds of restriction: actions, pages and
namespaces. They are additive with the existing sitewide model: a block with no
restrictions remains sitewide, and a block with at least one restriction is
partial. This ADR defines the data model, evaluation semantics and surfaces.

## Decision

### One restriction table

`apps/user/migrations/0014_partial_blocks.py` adds `BlockRestriction`:

- `block` — `ForeignKey(Block, on_delete=CASCADE, related_name="restrictions")`;
- `kind` — `action`, `page` or `namespace`;
- `value` — an action name, a normalized page-title key, or a namespace id as text;
- unique `(block, kind, value)`, ordered by `kind` and `value`.

A block with **zero** restriction rows is sitewide. There is no
`Block.is_partial` boolean column: the presence of rows is the source of truth, so
history remains append-only and an interrupted write cannot leave a mismatch.
`Block.is_partial`, `Block.restriction_summary` and `Block.restriction_values()`
expose the rows to read paths. `Block.soft` keeps its IP-only meaning.

### Service validation

`block_user()` and `block_ip()` accept
`restrictions: Sequence[dict | tuple] | None` where each item is
`{"kind": ..., "value": ...}` or a `(kind, value)` pair. Normalization happens in
`apps/user/services/blocks.py` and is shared by every surface:

- `action`: one of `edit`, `create`, `move`, `delete`, `upload`, `email`
  (`BLOCKABLE_ACTIONS`). `read` is intentionally not blockable.
- `page`: `apps.core.titles.normalize_title(value).key` (namespace prefix aware,
  case-folded uniqueness key).
- `namespace`: a known id in `apps.core.namespaces.namespace_registry()`, or a
  configured namespace name (case-insensitive, `_`/space folded).

`None` means sitewide. A supplied empty sequence, an unknown kind, an invalid
action, an unknown namespace, an invalid page title, a duplicate `(kind, value)`,
or a missing `kind`/`value` raises `InvalidBlock` and writes no row. `hide_user`
cannot be combined with partial restrictions: hiding is a sitewide privacy action.
`noemail` and `allow_usertalk` remain valid on partial blocks. Autoblocks derived
from a partial user block inherit the same restrictions. Restriction rows are
written in the same transaction as the block, and the operation-log `details`
records them.

### Evaluation

`apps.core.permissions.block_restriction()` prefetches active blocks and their
restrictions once per check (two queries, independent of row count). Reads are
never restricted.

- **Sitewide overrides partial.** If any active block has no restrictions, the
  legacy sitewide treatment applies to every non-read action.
- **Partial blocks union.** Otherwise an action is denied when any active partial
  block contains an `action` restriction for it, a `page` restriction matching the
  canonical page-title key, or a `namespace` restriction matching `page.namespace`.
  Unrelated actions and pages stay allowed, subject to the normal global and
  protection checks.
- **Creation path.** When `page is None` and the caller supplies
  `title`/`namespace`/`title_key` (as `create_page()` does), `edit` is treated as
  creation: an `edit` or `create` action restriction matches, and page/namespace
  restrictions are matched against the intended title. An `edit` action restriction
  therefore also denies creating pages, matching the shared permission.
- **Email.** `send_email` is denied by the `noemail` flag on any active block or by
  an `email` action restriction on a partial block.
- **Talk page.** `allow_usertalk` still grants only editing the target's own
  `User talk:` page, and only when **every** active block sets it. It does not
  override moves or deletes, and it does not bypass page/namespace restrictions for
  any other title.

### Surfaces

- REST: `BlockSerializer` nests `restrictions`; block create inputs accept a list of
  `{kind, value}` objects. Invalid restrictions return the standard error envelope.
  Hidden targets also redact their restriction rows because page titles can reveal
  activity.
- MediaWiki: `action=block` accepts pipe/comma-separated `pagerestrictions`,
  `namespacerestrictions` and `actionrestrictions`, validating actions, namespace
  ids/names and titles at the adapter boundary. `list=blocks` returns
  `restrictions` (page titles, MediaWiki-compatible), `pagerestrictions`,
  `namespacerestrictions` and `actionrestrictions`.
- Web UI: `/special/block/` adds action checkboxes, a page-title textarea and a
  namespace multi-select; the block and unblock pages render restriction badges.
  New interface strings use `{% ui %}` with `zh_Hans` translations.

### Anonymous IP blocks

The coarse `BlockedIpMiddleware` cannot resolve a target page. A partial IP block
therefore never denies safe methods and denies an unsafe method only when it names
a write action (`edit`/`create`/`move`/`delete`/`upload`). A restriction-free IP
block keeps the existing hard/soft behaviour, so sitewide IP enforcement is
unchanged. Page and namespace restrictions on IP targets are enforced by
`permissions.py` for authenticated callers; anonymous enforcement of those two
kinds remains a documented limitation.

No permissions or group seed lists change. Block creation still requires
`user.block_user` and lifting still uses `user.unblock_user`; lifting a block id is
unchanged and its restrictions disappear with the block only if the row is deleted
(CASCADE), not when it is lifted.

## Consequences

- Moderators can sanction one action, page or namespace while leaving the rest of
  the wiki usable.
- Existing blocks and callers that omit `restrictions` keep exact sitewide
  behaviour, including `noemail=True` defaults and talk-page unanimity.
- Multiple partial rows compose by union; a sitewide row always wins. This matches
  the conservative block-parity rule that a newer restrictive row cannot be
  overridden by a stale permissive one.
- Restriction checks stay at a constant query count because blocks and
  restrictions are prefetched together.
- Partial IP blocks are stored and round-trip through every surface, but anonymous
  page/namespace enforcement is coarser than for authenticated users.

## Rejected alternatives

- **A `partial` boolean on `Block` plus a nullable JSON field**: duplicates the
  source of truth, prevents a database uniqueness guarantee and makes per-kind
  queries awkward.
- **Store page ids instead of title keys**: the title projection already publishes
  a normalized key, and a page can be recreated or renamed; the key survives the
  common cases the block is meant to describe.
- **Evaluate only `action` restrictions**: page and namespace targeting is the main
  reason partial blocks exist.
- **Make the talk-page exception require unanimity only among sitewide rows**:
  a partial row that forbids editing must not be bypassed by an older block.
- **Enforce page/namespace restrictions in the IP middleware**: the middleware runs
  before URL resolution and has no trustworthy page context.
