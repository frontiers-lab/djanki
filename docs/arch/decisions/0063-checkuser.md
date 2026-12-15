# ADR 0063 — Privacy-sensitive CheckUser equivalent

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0020](0020-typed-hooks-and-plugin-host.md),
  [ADR 0024](0024-session-and-credential-lifecycle.md)

## Context

Abuse investigations need to answer the same questions MediaWiki's CheckUser
answers: which accounts edited from an IP, what user agent did they use, and which
accounts share those values. Djanki already keeps two audit tables, but neither is
suitable:

- `user.AuthEvent` is private and session-scoped. It exists for sign-in
  throttling, the owner's activity list and new-device notices; it has no page,
  block or rights events.
- `special.OperationLog` is the public, reader-visible operation history. By
  design it records the actor name and target but never the IP address or user
  agent, and it is exposed through `/special/log/` and the API.

Copying IP addresses and user agents into either table would either widen the
public surface or overload a table whose retention and read paths are built for a
different purpose. The new feature also handles personal data, so access must be
narrow and accountable rather than granted through a new group permission that
would change the seeded group counts.

## Decision

### Private append-only model

`apps/checkuser/models.py` adds `CheckUserEvent`, with migration
`checkuser.0001_initial`:

- `timestamp`, `event`, `actor` FK (nullable) and a `username` snapshot;
- `ip_address`, `user_agent`, `request_id`;
- `target_type`, `target_id`, `target_title`;
- `extra` JSON for the reason and operation details;
- `hidden` for moderation.

The recorder only inserts. The retention command is the only supported deletion
path; `set_hidden()` changes nothing but the moderation flag. The `actor` FK uses
`SET_NULL`, so the name snapshot survives account deletion.

### Recording at existing service boundaries

Recording uses the existing typed `operation` hook
(`apps.checkuser.apps.CheckUserConfig.ready()`), not new writes inside views:

| Boundary | Events |
| --- | --- |
| successful session sign-in | `auth.login` via `user_logged_in` |
| page write services | `page.created`, `page.edited`, `page.deleted` |
| protection and move services | `page.protected`, `page.moved` |
| block/rights services | `user.blocked`, `user.unblocked`, `user.rights_changed` |

The hook runs inside the same transaction as the domain change, but the recorder
saves through a nested savepoint and catches every exception. A missing or broken
CheckUser table therefore cannot abort a sign-in or edit. Login is recorded from
the signal because the signal is the shared `login()` boundary and carries the
request; it still writes audit state only, never domain state.

The operation hook receives no request. `CheckUserContextMiddleware` captures the
client IP (via `apps.user.network.client_ip`), user agent and a sanitized
`X-Request-Id` (or a generated id) into a `ContextVar` for the request lifetime.
Service-only writes are recorded with a null IP and empty user agent.

### Bounded, redacted lookup service

`apps/checkuser/services.py` exposes `lookup_user`, `lookup_ip` and `lookup_ua`.
Each returns a `LookupResult` with at most 200 events (ordered newest first) and
at most 25 rows per IP, user-agent and account aggregate, plus `total_events` and
a `truncated` flag. Related accounts are derived from the subject's top IPs and
user agents, keeping the fan-out bounded.

`viewer` controls hidden-row visibility. Hidden rows are excluded before any
aggregate is computed, so a hidden IP, user agent or account cannot reappear in a
shared-value count for a caller who is not a superuser. A superuser sees hidden
rows with a marker.

### Superuser-only UI and accountable lookups

`/special/checkuser/` renders three lookup forms, an event table, aggregate tables
and the retention note. There is no new permission and no group-seed change:
access is `request.user.is_superuser`, and anonymous or ordinary callers receive
`403`. The special index shows the link only to superusers.

Every recognized, non-empty lookup writes `checkuser.lookup` to `OperationLog`
with the actor, mode and event count, plus a fixed error code for an invalid IP.
Only a resolved account contributes its ID and canonical username. Raw query
text, including IP addresses and user agents, stays out of the operation log.
The row is intentionally written through
`record_operation()` rather than the hook so no second CheckUser row is created.
The operation log is the accountability trail; the CheckUser table itself is not
exposed through the public log listings.

### Retention

`DJANKI_CHECKUSER_RETENTION_DAYS` defaults to 90. `manage.py purge_checkuser
[--days N]` deletes rows older than the cutoff and reports the count. Retention is
an operator responsibility: the app does not delete on read, and tests cover both
the default and an explicit window.

## Consequences

- CheckUser data is personal data: IP addresses, user agents and account names
  are stored for the retention window. Deployments should schedule
  `purge_checkuser` and keep the window as short as investigations allow.
- Every page edit adds one private row. This is deliberate for abuse response;
  the indexed queries and bounded lookups keep the read side predictable.
- Hidden rows protect sensitive investigations from other superusers only in the
  sense of being marked; the flag is not a substitute for access control.
- No API endpoint, no new dependency, no new permission and no group-count change.
- The Rust services, outbox and public log contracts are untouched.

## Alternatives considered

- **Reuse `AuthEvent`.** Rejected: it is throttling/session state, has no page or
  moderation events, and its owner-facing read path is wrong for investigations.
- **Extend `OperationLog` with IP/user agent.** Rejected: that table is public
  through `/special/log/` and the API; extending it would leak personal data and
  break the existing privacy boundary.
- **Add a `checkuser` permission and seed it into a group.** Rejected: it changes
  the seeded group permission counts and grants a broad capability. Superuser-only
  access is narrower and matches the MediaWiki CheckUser default.
- **Record only from signals.** Rejected: signals do not know the IP for page,
  block or rights writes, and writing domain state from signals is forbidden.
