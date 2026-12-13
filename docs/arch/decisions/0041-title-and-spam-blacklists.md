# 0041 — Config-driven title, username and spam blacklists

- Status: Accepted
- Date: 2026-12-13
- Spec: Workstream BL (TitleBlacklist and SpamBlacklist equivalents)

## Context

MediaWiki sites commonly install the bundled `TitleBlacklist` and
`SpamBlacklist` extensions. They let an operator reject page titles, account
names and external links from trusted regular expressions without shipping
custom code or reopening every write path. Djanki had no equivalent: title
normalization accepted any well-formed title, `register_user` accepted any
free username, and edits could add arbitrary external URLs.

The constraints are the usual ones. Every write path already funnels through
`apps/core/services/` (`create_page`, `edit_page`, `move_page`) and
`apps/user/services/accounts.register_user`, so a check belongs there rather
than in signals or individual views. The REST API, MediaWiki adapter and
browser must share one policy. Configuration should stay environment-driven,
like `DJANKI_NAMESPACES` and the service URLs, and the default must preserve
today's behaviour.

## Decision

1. **Settings.** Three new settings read a newline-separated list of
   case-insensitive regular expressions from the environment in
   `config/settings/base.py`; all default to the empty string:

   | Setting | Value checked |
   | --- | --- |
   | `DJANKI_TITLE_BLACKLIST` | normalized full page title, including the namespace prefix |
   | `DJANKI_USERNAME_BLACKLIST` | requested account name |
   | `DJANKI_SPAM_BLACKLIST` | each external http(s) URL in new main-slot text |

   Blank lines and lines whose first non-space character is `#` are ignored.
   Each remaining line compiles with `re.IGNORECASE` and matches with
   `re.Pattern.search`, so a pattern blocks anywhere in the value; operators
   anchor with `^`/`$` when they need an exact match.

2. **One service module.** `apps/core/services/blacklists.py` owns compilation,
   matching and the public helpers: `check_title_allowed`,
   `check_property_titles_allowed`, `check_content_allowed`,
   `is_username_blacklisted` and `extract_external_urls`. Compiled patterns are
   cached per distinct raw settings value with `functools.lru_cache`, so a page
   write compiles nothing after the first use and `override_settings` in tests
   naturally selects a fresh cache entry. An invalid pattern is logged and
   skipped instead of failing every request.

3. **Title check.** `create_page` checks the normalized primary title and then
   every alias in the properties object; `edit_page` checks the titles whenever
   a properties slot is submitted; `move_page` checks the destination title
   before it writes. The compared value is `NormalizedTitle.full_title`, so
   `user:bad` can be blocked without blocking `bad` in the main namespace. A
   rejection raises `TitleBlacklisted` (`title_blacklisted`, HTTP 400). It
   subclasses `InvalidTitle`, so existing browser form handlers and the generic
   API domain-error envelope already report it, while REST clients get the more
   specific code.

4. **Username check.** `register_user` checks the trimmed username before the
   uniqueness query and raises `UsernameBlacklisted`
   (`username_blacklisted`, HTTP 400), a subclass of `InvalidRegistration`.
   There is no account-rename service today; if one is added it must call
   `is_username_blacklisted` on the destination name. The browser registration
   view already catches `InvalidRegistration`, and the API envelope handles the
   subclass automatically.

5. **Spam check.** `create_page` and `edit_page` scan only the *new* main-slot
   text supplied by the caller, before any row is written. The extractor
   matches bare `http(s)://` URLs, Markdown link targets, Markdown autolinks and
   Wikitext `[url label]` targets; internal `[[...]]` links have no scheme and
   are never extracted. Unchanged slots, properties-only edits and historical
   revisions are not scanned, so a later policy change does not retroactively
   reject reads or unrelated edits. A hit raises `SpamDetected`
   (`spam_detected`, HTTP 400, details carry the first offending URL), a
   subclass of `ContentValidationError` so browser handlers keep working.

6. **No new storage or dependencies.** The lists are configuration, not a
   database model, and the implementation uses only `re`, `logging` and
   `functools`. No migration is required. Plugin hooks can still transform text
   after the service check; a plugin that adds links is trusted code and remains
   responsible for its own policy.

## Consequences

- Operators can deploy MediaWiki-style anti-spam policy with environment
  variables and no schema change. Empty settings are an exact no-op.
- All surfaces inherit the checks because they live in the services; no view,
  serializer or MediaWiki module contains a duplicate path.
- The error codes are stable (`title_blacklisted`, `username_blacklisted`,
  `spam_detected`) and appear in the standard `{"error": {"code", "message",
  "details"}}` envelope.
- Patterns are trusted configuration. Python's `re` module has no timeout, so a
  catastrophic pattern can still stall a worker. Operators must supply
  linear-time expressions; the module docstring and core app documentation say
  so explicitly. The alternative — a second regex engine with timeouts — would
  add a dependency that this workstream deliberately avoids.
- Title checks are case-insensitive in the pattern and compare against an
  already normalized (NFC, whitespace-collapsed, first-letter-normalized) full
  title, so the blacklist sees the same string that `TitleBinding` stores.
