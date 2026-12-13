# ADR 0012: IP and range blocks

Status: Accepted (2026-11-29)

## Context

`Block` previously targeted only `WikiUser` rows. Anonymous vandals cannot be
sanctioned through user blocks, and shared-address abuse (schools, NAT, proxies) needs
range blocks — the first item left on the P1 backlog. Enforcement for anonymous
requests also had a gap: `apps.core.permissions` only evaluates user-targeted blocks,
so a blocked user's traffic pattern through a fresh IP went unchecked for anonymous
read paths.

## Decision

- **One `Block` model, three target kinds.** `target` (user FK, now nullable),
  `target_ip` (`GenericIPAddressField`) and `target_range` (canonical CIDR text) with
  a database `CheckConstraint` enforcing exactly one non-null target. History,
  expiry, lift fields and `no_create` semantics are unchanged for all kinds.
- **Range bounds.** IPv4 ranges must be `/16` or narrower, IPv6 `/64` or narrower
  (MediaWiki-compatible). Values are stored normalized via
  `Block.normalize_range()` (`ipaddress.ip_network(strict=False)`).
- **Matching is Python-side.** CIDR containment is not portable across SQLite and
  PostgreSQL, so `Block.active_blocks_for_ip(ip)` fetches indexed candidates
  (exact IP + non-empty ranges) and tests containment with `ipaddress`. The candidate
  query is indexed; the Python pass is O(candidate blocks).
- **Enforcement via middleware.** `apps.user.middleware.BlockedIpMiddleware` rejects
  unauthenticated requests from blocked IPs/ranges with the standard error envelope
  (`403 ip_blocked`). It recognizes credentials it cannot resolve yet — the
  `Authorization` header (token auth resolves inside DRF) and session auth IDs — and
  lets them through; user-targeted checks continue to govern authenticated traffic.
- **Write services.** `block_ip(ip=…|range=…)` and `unblock_ip(...)` join
  `block_user`/`unblock_user`, all delegating to a shared `_place_block`. API:
  `POST /api/v1/blocks/` (polymorphic target), `POST /api/v1/blocks/lift`,
  `GET /api/v1/blocks/ip/?ip=…`; the per-user endpoints remain for compatibility.

## Consequences

- Anonymous abuse can now be sanctioned without accounts; `no_create` also applies to
  account creation from blocked addresses once registration exists.
- The middleware is coarse by design: hard blocks stop anonymous reads too. Soft
  (edit-only) IP blocks are implemented: `soft=True` rows allow safe reads and reject
  unsafe methods for anonymous and authenticated clients.
- `WikiUser.is_currently_blocked` still reflects user blocks only — IP blocks are not
  attributed to accounts; derived autoblocks are placed only on explicit
  `autoblock=True`.
- SQLite tests exercise the same Python containment path as PostgreSQL, so behavior
  is identical across CI jobs.

## Rejected alternatives

- **Separate `IpBlock` model**: duplicates expiry/lift/history logic and forces
  unions at every query site.
- **Database CIDR matching** (PostgreSQL `<<`): breaks SQLite parity, and the repo
  rule is Python-side normalization for cross-backend determinism.
- **DRF permission class instead of middleware**: misses non-DRF surfaces (admin,
  future webui) and cannot fire before view dispatch.

## Follow-up work

- Autoblock triggers (implemented): on a user block with `autoblock=True`, the
  last-used IP is captured and a derived block is placed and lifted with its source.
- Soft (edit-only) blocks (implemented): `block_ip(soft=True)` writes the flag and
  `BlockedIpMiddleware` distinguishes safe reads from unsafe methods.
- `noemail`, `allow_usertalk`, `hide_user`, block-id lift and the typed
  `block.create`/`block.lift` hooks are covered by
  [ADR 0029](0029-block-parity.md).
