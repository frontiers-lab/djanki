# 0045 — MediaWiki Action API protocol compatibility

- Status: Accepted
- Date: 2026-12-13
- Spec: Action API `formatversion`, error envelope and global parameters

## Context

`/api.php` already translated a deliberately small action subset to the core
services, but the wire protocol diverged from MediaWiki in ways that break
ordinary clients and scripts:

- `formatversion` was not recognised, so `action=parse` always nested HTML under
  `text: {"*": ...}` and `prop=revisions` always used the classic `"*"` key.
- Errors used Djanki's REST envelope (`{"error": {"code", "message", "details"}}`)
  with real 4xx statuses, while the Action API is expected to return
  `{"error": {"code", "info", "details"?}}` and HTTP 200 for API-level failures.
- The generic parameters that clients send unconditionally — `maxlag`, `assert`,
  `assertuser`, `requestid`, `curtimestamp` — were rejected as unknown
  parameters.

The goal is protocol compatibility, not a second domain model. The REST
`/api/v1/` surface is the first-party contract and must keep its existing
envelope and status codes.

## Decision

1. **`formatversion` is accepted and validated.** The adapter accepts `1`
   (default) and `2`; any other value is a `badvalue` error. Only the shapes
   listed below change. Every other query list/meta module keeps its current
   shape under both versions, because emulating every v2 list shape would be a
   large, low-value rewrite. This is the supported v2 subset:

   | Shape | `formatversion=1` | `formatversion=2` |
   | --- | --- | --- |
   | `action=parse` `text` | `{"*": "<html>"}` | `"<html>"` |
   | `prop=revisions` content | `"*": "<text>"` | `"content": "<text>"`, `"contentmodel": "<model>"` |
   | `parse` metadata | `title`, `pageid`, `revid` | unchanged |
   | query pages/lists/metas | existing shapes | unchanged |

   `formatversion` is a per-request output switch; it never changes stored
   content, title resolution or revision selection.

2. **The Action API uses MediaWiki's error envelope and HTTP 200.** Requests
   routed to `api.php` are recognised in `apps.api.errors.api_exception_handler`
   by the `mediawiki-api` resolver match. Domain and DRF failures become
   `{"error": {"code", "info", "details"?}}`; the Djanki code is preserved as
   `error.djanki_code`, and the existing structured payload moves to
   `error.details`. API-level 4xx failures return HTTP 200; 5xx responses keep
   their status because they signal a server fault rather than a protocol
   error. REST requests continue to use `{"error": {"code", "message",
   "details"}}` and their original status codes.

   Domain codes map to their nearest MediaWiki code:

   | Djanki code | MediaWiki code |
   | --- | --- |
   | `permission_denied` | `permissiondenied` |
   | `page_not_found` (title) | `missingtitle` |
   | `page_not_found` (pageid) | `nosuchpageid` |
   | `revision_not_found` | `nosuchrevid` |
   | `edit_conflict` | `editconflict` |
   | `title_conflict` | `articleexists` |
   | `invalid_title` | `invalidtitle` |
   | `rollback_error` | `rollbackfailed` |
   | `unknown_tag`, `inactive_tag`, `invalid_block`, `invalid_content` | `badvalue` |
   | `spam_detected` | `spamblacklist` |

   Unmapped domain codes and validation failures fall back to the Djanki code or
   `badvalue`; the original is always available in `djanki_code`.

3. **Global parameters are real but bounded.** They are validated by
   `MediaWikiActionSerializer` and applied in the view:

   - `maxlag` accepts a non-negative integer. Djanki has no database replica
     lag, so it is a compatibility no-op that always succeeds. The adapter does
     not invent a lag value or reject an in-range request.
   - `assert=user|bot|anon` and `assertuser=<name>` are checked against the
     authenticated request user before the action runs. Failures use
     MediaWiki's `assertuserfailed`, `assertbotfailed`, `assertanonfailed` and
     `assertnameduserfailed` codes and HTTP 200. `assert=bot` checks Djanki's
     `user.bot` right, which is the bot-group grant exposed through `userinfo`.
   - `requestid` is a printable-ASCII string of at most 255 characters and is
     echoed at the response top level, including on error responses.
   - `curtimestamp=1` adds a top-level `curtimestamp` to successful responses.
     It is omitted on error responses.
   - `assertuser` implies `assert=user` when `assert` is absent, mirroring
     MediaWiki.

   Unknown parameters are still rejected; only these recognised globals were
   added to the allowlist.

## Consequences

- Common client libraries and scripts can send their standard globals and read
  parse/revision content without adapter-specific handling.
- Error handling is surface-specific: REST keeps its stable contract while
  `/api.php` gains MediaWiki semantics. Code that previously inspected a Djanki
  code on `/api.php` must read `error.djanki_code`; the structured payload is
  still under `error.details`.
- The v2 subset is intentionally partial. A client that expects v2 array-shaped
  page lists or v2 `query.pages` objects is still unsupported; the documented
  table is the contract until a future workstream widens it.
- `maxlag` deliberately reports no lag. This is documented rather than faked so
  operators are not given a false backpressure signal.
- No migration or new dependency is required. The behaviour lives in the
  adapter serializer, view and error handler, so the domain services and REST
  API are unchanged.
