# ADR 0071: Friendly permission errors and subsequent-IP autoblocks

- **Status:** Accepted
- **Date:** 2026-12-14
- **Extends:** [ADR 0012](0012-ip-and-range-blocks.md),
  [ADR 0024](0024-session-and-credential-lifecycle.md),
  [ADR 0029](0029-block-parity.md), [ADR 0035](0035-partial-blocks.md)

## Context

Two related gaps remained after the block and partial-block work:

1. Browser action routes answered a denial with a bare `HttpResponseForbidden`
   string. A reader could not tell whether the cause was a missing global
   right, a block, direct protection or protection inherited through a template,
   and there was no sign-in, unblock, create or search link. Page-not-found on
   action routes (`/move/{title}`, `/delete/{title}`, …) used the framework 404
   instead of the wiki's own missing-page page. IP blocks returned the JSON
   `ip_blocked` envelope even for browser navigation.
2. `block_user(autoblock=True)` created one derived IP block for
   `WikiUser.last_used_ip` only. A blocked account that used another address,
   or that had already moved to a new address before the block, could continue
   with no derived cover; the same address was historically available in the
   private `AuthEvent` and `UserSession` projections but was never consulted.

The API surfaces were already correct and must remain unchanged.

## Decision

### One structured denial, two renderers

`apps.core.permissions.denial()` mirrors `can()` and returns an
`AccessDenial(reason, required_level, block)` or `None`. Reasons are
`anonymous`, `inactive`, `blocked`, `permission`, `interface`, `deleted`,
`protection`, `cascading` and `read`. `can()` continues to return a bool and
keeps its existing query shape; the richer lookup runs only after a browser view
has already decided to show an error. For a block, `denial()` attaches the first
active sitewide row (or the first active row) so the page can show the stored
reason, issuer and expiry without another lookup. Direct versus cascading
protection is distinguished with the same priority table `can()` uses.

`apps.webui.errors` renders `webui/templates/webui/error.html` with the action,
target title, translated reason, required protection level, block detail and the
links that apply:

- anonymous — sign in with the current path as `next`;
- blocked — the caller's own `User talk:` page to request an unblock;
- not found — create the title (when the caller may) and search for it;
- always — return to the page or the main page.

Permission, block and protection denials return `403`; missing action targets
return `404`. Read-path suppression and deletion keep their existing `404`
privacy behaviour and do not route through the shared page. Covered paths are
edit (existing and missing titles), create, properties, TemplateData, move,
delete, undelete, protect, upload and watch.

The API renderers are untouched: `apps.api.errors` still produces
`{"error": {"code", "message", "details"}}`, the MediaWiki adapter still
produces its `{"error": {"code", "info", ...}}` shape and the HTTP-200 convention
still applies at `/api.php`.

`BlockedIpMiddleware` now chooses a renderer by target. `/api/`, `/internal/`
and `Accept: application/json` callers keep the existing JSON envelope;
browser routes get the shared page with the matching block's reason and expiry.
An authenticated caller that is itself the source of a derived autoblock is not
rejected by that derived row, because its user-targeted block already explains
the state. Other callers from the same address still see the soft IP row.

### Derive autoblocks from bounded private history

`apps.user.services.blocks.recent_ips_for_user()` combines:

- `WikiUser.last_used_ip` (first);
- `AuthEvent.ip_address` rows for the user inside the lookback window, newest
  first;
- `UserSession.ip_address` rows whose `last_seen_at` is inside the same window,
  newest first.

Values are normalized with `ipaddress.ip_address()`, deduplicated and truncated
to the configured count. The scan is bounded by

- `DJANKI_AUTOBLOCK_LOOKBACK_HOURS` — default `24`, `0` disables;
- `DJANKI_AUTOBLOCK_MAX_IPS` — default `5`, `0` disables;
- a hard ceiling of 50 IPs and a `max_ips × 20` row scan per source.

No new model, column, permission or dependency is introduced. A
`WikiUser.last_used_ip` value is included even when no audit row remains, which
keeps the previous single-IP behaviour as a subset of the new behaviour.

`block_user(autoblock=True)` calls `derive_autoblocks_for_source()` after the
source row is written. `derive_autoblocks_for_source()` refuses a source that is
not an active, user-targeted block with `autoblock=True`, so an ordinary block
never creates IP rows. Each derived row is a soft single-IP `Block` with
`autoblock=True`, `autoblock_source=source`, the source reason and expiry, and
the source `no_create`, `noemail` and partial `BlockRestriction` rows. Existing
active derived rows for the same source and address are reused. The derived
rows therefore allow safe reads, reject write methods, and expire exactly when
the source expires.

Only explicit autoblock requests derive IP rows. That is the shared-address
safeguard: a normal block cannot catch other users of an address, while a
moderator who requests an autoblock accepts the usual MediaWiki-style collateral
risk of the soft row. The source account itself is excluded from its own derived
row in the middleware, so it sees its user-block page rather than a generic IP
error.

### Subsequent addresses

`BlockedIpMiddleware` already records the authenticated caller's address on each
request. `WikiUser.record_last_used_ip()` now reports whether the value changed.
Only on a change does the middleware call `maintain_autoblocks()`, which:

1. finds active user-targeted blocks with `autoblock=True`;
2. computes the bounded recent addresses with the current address first;
3. calls `derive_autoblocks_for_source()` for each source.

This covers a blocked account that moves to a new address after the block, while
keeping the common same-address request path free of block writes. A derived row
never outlives its source: it carries the source expiry, and
`unblock_user()`/`unblock_block()` already lift `autoblock_source` rows. If no
autoblock-enabled source exists, the helper returns without writing.

### Privacy and retention

The feature reads persistence that already exists:

- `AuthEvent` is the private authentication audit (IP, user agent, device); it
  is never mirrored into the public operation log.
- `UserSession` stores the last observed address for session management.
- `WikiUser.last_used_ip` is the existing denormalized autoblock hint.

The autoblock feature stores no user agent, session key or device metadata in a
new place. Derived `Block` rows contain the IP address and the normal block
fields, so they are visible on block logs and listings to callers with the
existing block rights, exactly like a manually placed IP block. The bounded
lookback and count limit how much account history one block placement can read
and expose. Retention follows the existing `AuthEvent`, `UserSession` and
`Block` rows; this ADR adds no cleanup schedule and no new retention period.
Operators who shorten `DJANKI_AUTOBLOCK_LOOKBACK_HOURS` reduce both the
collateral surface and the amount of private history consulted.

## Consequences

- Browser users get an actionable explanation and the correct status instead of
  a bare 403/404, without changing any API envelope.
- A block with autoblock requested covers the account's recent addresses and
  continues to cover new addresses on first use after the block.
- Ordinary blocks remain IP-free; explicit autoblocks are soft, inherit the
  source expiry and partial restrictions, and lift with the source.
- Block creation may write several derived rows and their operation-log entries;
  the count is bounded (default five) and the recent-IP scan is bounded.
- The source account is never hidden behind a generic IP error; other callers
  from a blocked address still see the soft row.

## Rejected alternatives

- **A new `UserIpObservation` model**: duplicates `AuthEvent`/`UserSession` and
  would need its own retention and privacy policy.
- **Block only the last-used IP, as before**: misses an account that moved
  before the block and every address after it.
- **Derive IPs for every block automatically**: would catch shared addresses
  without an explicit moderator decision and violate the existing opt-in
  `autoblock` flag.
- **Reuse the JSON envelope on browser routes**: gives no reason and no next
  step, and an HTML error inside an API client would break the documented
  contract, so the renderer is selected per target.
- **Put the denial explanation inside `can()`**: adds queries and a larger
  contract to every permission check; the explanation is only needed on the
  failure path.
- **Keep page-not-found as a framework 404 on action routes**: the wiki already
  has a missing-page page with create and search links; action routes should use
  the same vocabulary.
