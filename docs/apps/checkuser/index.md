# CheckUser App

`apps/checkuser` is Djanki's privacy-sensitive CheckUser equivalent: a private,
append-only audit trail that lets **superusers only** correlate an account, an IP
address or a user agent during an abuse investigation. See
[ADR 0063](../../arch/decisions/0063-checkuser.md).

## Privacy statement

CheckUser data is personal data. The table stores IP addresses, user agents and
account names, so:

- the UI is restricted to `is_superuser`; there is **no** seeded permission and no
  group-count change;
- every lookup is audited as `checkuser.lookup` with the actor, mode and event
  count, without copying free-form search text into the operation log;
- lookups are bounded: at most 200 event rows and 25 values per aggregate table;
- hidden rows are removed from events **and** from the IP/user-agent/account
  aggregates for every caller who is not a superuser;
- events expire after `DJANKI_CHECKUSER_RETENTION_DAYS` days (default **90**) and
  the `purge_checkuser` command enforces that window;
- recording is fail-open: a missing or broken table never blocks sign-in, editing,
  moving, protecting, deleting, blocking or a rights change.

## Model

`CheckUserEvent` (`apps/checkuser/models.py`, migration `checkuser.0001_initial`):

| Field | Meaning |
| --- | --- |
| `timestamp` | Write time; indexed for retention and newest-first listing |
| `event` | Operation event name (`page.edited`) or `auth.login` |
| `actor` / `username` | Actor FK (null after account deletion) plus a name snapshot |
| `ip_address` | Client IP, resolved through `apps.user.network.client_ip` |
| `user_agent` | Browser/client user agent (512 characters) |
| `target_type` / `target_id` / `target_title` | Page or user the event acted on |
| `request_id` | Sanitized `X-Request-Id` or a generated per-request identifier |
| `extra` | Reason and the operation payload (`details`) |
| `hidden` | Moderation marker; superuser-only |

Rows are append-only. The recorder only inserts, and the retention command is the
only supported deletion path. `set_hidden()` toggles the moderation flag without
changing event data.

## Recorded boundaries

The recorder registers on the existing `operation` hook, so it writes from the
same transaction as the domain change without adding a second write path:

| Event | Source |
| --- | --- |
| `auth.login` | Django `user_logged_in` signal from `login()` |
| `page.created` | `apps.core.services.pages.create_page` |
| `page.edited` | `apps.core.services.pages.edit_page` |
| `page.deleted` | `apps.core.services.pages.delete_page` |
| `page.protected` | `apps.core.services.protection.protect_page` |
| `page.moved` | `apps.core.services.moves.move_page` |
| `user.blocked` / `user.unblocked` | `apps.user.services.blocks` |
| `user.rights_changed` | `apps.user.services.rights.change_user_groups` |

Other operation events are ignored. The hook listener catches every exception, so
CheckUser can never veto the surrounding write.

### Request attribution

The operation hook does not receive an `HttpRequest`.
`CheckUserContextMiddleware` captures the client IP, user agent and request id in
a `ContextVar` for the duration of the request; `record_operation_event()` reads
it. Management-command and service-only writes are still recorded, with a null
IP and an empty user agent. `apps.user.network.client_ip` honours forwarded
headers only from `DJANKI_TRUSTED_PROXIES`.

## Services

`apps/checkuser/services.py`:

| Function | Behaviour |
| --- | --- |
| `record_event(**fields)` | Insert one row in a savepoint; return `None` on failure |
| `record_operation_event(**context)` | Operation-hook listener; ignores unlisted events and never raises |
| `record_login(request, user)` | Login-signal listener helper; uses the request context or derives one |
| `lookup_user(user, viewer=...)` | Events, IPs, user agents and accounts sharing the subject's top IPs/agents |
| `lookup_ip(ip, viewer=...)` | Events from one IP with their accounts and user agents |
| `lookup_ua(user_agent, viewer=...)` | Events with one user agent with their accounts and IPs |
| `set_hidden(event_id, hidden=...)` | Toggle the moderation flag only |

`LookupResult` contains `events`, `ips`, `user_agents`, `accounts`,
`total_events` and `truncated`. `Aggregate` rows carry `value` and `count`.
Defaults are `MAX_LOOKUP_EVENTS = 200` and `MAX_AGGREGATE_ROWS = 25`; `truncated`
is true when older events exist beyond the returned page. Hidden rows are
filtered before any aggregate is computed, so a hidden IP or user agent cannot
leak through a shared-value count.

## UI

`/special/checkuser/` (`apps.webui.views.checkuser.special_checkuser_view`) is
superuser-only: anonymous and ordinary users receive `403`. It provides separate
username, IP and user-agent forms, an event table, IP/user-agent/account
aggregate tables, and the retention note. The special index links the page only
for superusers. An invalid IP is reported without a query; an unknown account is
reported without events. Every recognized non-empty lookup writes
`checkuser.lookup` to `OperationLog` with `target_type="checkuser"` and
`{mode, events}` in the details. Invalid addresses also set `error="invalid_ip"`.
Only a resolved account supplies its ID and canonical username. IP, user-agent
and unknown-account lookups leave the target ID null and the title empty.
This policy applies to new records; it does not rewrite historical audit rows.

## Retention

```bash
python manage.py purge_checkuser                 # setting default: 90 days
python manage.py purge_checkuser --days 30
```

`DJANKI_CHECKUSER_RETENTION_DAYS` (environment variable of the same name) sets
the default. The command deletes rows whose `timestamp` is older than the cutoff
and prints the number removed. Schedule it alongside the other maintenance
commands; nothing deletes rows automatically on read.

## Tests

`apps/checkuser/tests/test_checkuser.py` covers:

- every recorded service boundary, including login IP/user-agent capture;
- operation-hook request attribution and filtering of unlisted events;
- user/IP/user-agent aggregation and related-account discovery;
- result bounds and `truncated`;
- hidden-row redaction from events and aggregates, plus the superuser view;
- default and explicit retention windows;
- fail-open recording when `CheckUserEvent.save` raises;
- the superuser-only UI, the special-index link and lookup auditing.
