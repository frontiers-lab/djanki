# ADR 0061 — Per-action write rate limits

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0024](0024-session-and-credential-lifecycle.md),
  [ADR 0040](0040-captcha-confirmedit.md),
  [ADR 0045](0045-action-api-protocol-compatibility.md)

## Context

A public wiki needs a cheap answer to a burst of write attempts from one account
or one IP: rapid page creation, repeated moves, file-version uploads, or scripted
account registration. MediaWiki operators know this control as `$wgRateLimits`,
which declares per-action counts for actor classes such as `user`, `newbie` and
`ip`. Djanki already has anti-automation pieces — the simple CAPTCHA (ADR 0040),
block checks and failed-sign-in throttling — but no general counter for ordinary
write actions.

The counter must not add a model or migration. A rate limit is operational state,
not durable domain history: losing it on a cache flush is acceptable, and writing
a row per attempt would make a hot abuse path hit the database. Django already
ships a cache framework, and both the REST API and the MediaWiki adapter flow
through the same write services, so enforcement belongs there rather than in
each view.

## Decision

### Setting

`settings.DJANKI_RATE_LIMITS` is read from the environment of the same name and
defaults to the empty string (disabled). The value is either a JSON object or a
compact `;`-separated list:

```bash
DJANKI_RATE_LIMITS='{"edit": {"user": [10, 60], "newbie": [5, 60]}, "move": {"user": [3, 60]}, "upload": {"user": [5, 60]}, "register": {"ip": [5, 3600]}}'
DJANKI_RATE_LIMITS='edit:user=10/60;edit:newbie=5/60;register:ip=5/3600'
```

Each rule is `[count, window_seconds]`; the window is a fixed window in seconds.
Malformed JSON, unknown actor classes and malformed entries are logged and
skipped, so an operator typo disables that rule instead of breaking writes.
Parsing is cached by the raw settings value.

### Actor classes

| Class | Identity | Meaning |
| --- | --- | --- |
| `user` | user id | signed-in account at or above the autoconfirm thresholds |
| `newbie` | user id | signed-in account younger than `SiteConfig.autoconfirm_age_days` or with fewer edits than `autoconfirm_edit_count`; falls back to the `user` rule if no `newbie` rule exists |
| `anon` | request IP | anonymous page write |
| `ip` | request IP | registration (no actor account exists yet) |

The newbie classification reuses the existing autoconfirm thresholds and does not
promote anyone. A superuser and a member of `autoconfirmed` are not newbies. An
anonymous request without a usable IP is not limited: sharing one fallback
counter would let a single caller exhaust every anonymous allowance.

### Counter

`apps/core/services/rate_limits.py` exposes:

- `check_rate_limit(action, actor, request_ip=None)` — resolve the actor class,
  increment the counter and raise `RateLimited` when it exceeds the rule.
- `load_rate_limits(raw=None)` — parse the setting (a mapping or string).
- `rate_limits_exempt()` — context manager that suppresses nested checks.

The counter key is
`djanki:ratelimit:{action}:{actor_class}:{identity}:{window_number}`. The window
number is `int(now // window)`, so expiry needs no sweep: a new window is a new
key with a fresh count, and the cache timeout discards the old one.
`cache.add(key, 0, timeout=window)` seeds the counter and `cache.incr` updates it.
The cache backend is whatever Django is configured with; the default
`LocMemCache` is process-local, so a multi-process deployment should configure a
shared cache for a site-wide limit.

`RateLimited` is a `DomainError` with code `ratelimited`, HTTP status 429 and
details `{action, actor, limit, window, retry_after}`. `retry_after` is the
number of whole seconds until the current window ends (at least 1).

### Enforcement

Checks live in the write services, so the browser, REST and the MediaWiki adapter
share one counter:

| Action | Service |
| --- | --- |
| `edit` | `create_page`, `edit_page` |
| `move` | `move_page`, `move_file` |
| `upload` | `upload_file` (new file and new version) |
| `register` | `register_user` |

Some public services perform internal writes that are part of the outer action,
not separate user actions. A move writes the title revision and a redirect page;
an upload may create a description page; a bulk XML import writes one page per
document element. Those nested `edit` checks run inside `rate_limits_exempt()`, so
a move consumes one `move` token rather than also consuming `edit` tokens, and an
import does not exhaust the importer's edit quota. The exemption is a
`ContextVar`, so it is scoped to the call and safe for thread and task
concurrency.

### Surfaces

- REST returns HTTP 429 with `{"error": {"code": "ratelimited", ...}}` and a
  `Retry-After` header.
- The MediaWiki Action API preserves its HTTP-200 convention and returns
  `{"error": {"code": "ratelimited", "info": ..., "details": ...}}`; the Djanki
  code is the same value, so `djanki_code` is omitted.
- Browser forms add the friendly message from `RateLimited` to the form and
  render with status 429.
- `register_user` raises `RateLimited`; the registration view catches it like
  `InvalidRegistration`.

## Consequences

- Operators get a familiar, declarative abuse control that can be tuned without
  code, and requests are rejected before any content, revision, file or account
  row is written.
- The counter is intentionally best-effort. The local-memory cache does not
  coordinate processes, and a failover or cache flush resets counters. That is
  acceptable for abuse mitigation; blocks and CAPTCHA remain the durable
  defenses.
- A signed-in attacker can still spread attempts across accounts. Limits are per
  identity, with no global action bucket; operators can add an `anon` rule for
  anonymous traffic and use blocks for accounts.
- The `newbie` classification costs one group lookup for signed-in accounts when
  a `newbie` rule exists, plus one `Revision` count when the account is not
  already autoconfirmed. Both queries are skipped when no `newbie` rule is
  configured.
- No model, migration, permission or dependency is added. The limit is not an
  authorization gate: it never grants a right and always runs after the normal
  permission check, so an unauthorized caller still sees `permission_denied`.

## Rejected alternatives

- **A database table of attempts.** It would add a migration and turn every
  write into an extra insert and scan. The cache already provides the needed
  fixed-window primitive.
- **Sliding-window logs.** A sorted set per actor needs a dependency or a custom
  cache implementation and makes the failure mode harder to explain. A fixed
  window matches `$wgRateLimits` closely enough for abuse control.
- **Enforcing in each view.** REST, the Action API and the browser would drift,
  and a future surface could forget the check. The write services are the shared
  choke point.
- **Exempting superusers and bots.** The task is to bound write rate, not to
  authorize it; operators who need an exemption can raise the rule or run
  maintenance through the import right, which is already exempt.
- **Counting nested writes as separate edits.** A move would consume three
  tokens and an upload two, making configured numbers surprising and quickly
  blocking ordinary use.
