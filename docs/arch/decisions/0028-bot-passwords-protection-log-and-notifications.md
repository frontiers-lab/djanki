# 0028 — Bot-password management, protection log and expiry notifications

- Status: Accepted
- Date: 2026-12-13
- Spec: `docs/superpowers/plans/2026-12-13-followups.md` (Workstream D)

## Context

Three related gaps remained after the credential, protection and special-page work:

1. Bot passwords could only be managed inside the preferences tokens tab. There was
   no dedicated page, no MediaWiki-style `Special:BotPasswords` entry point, and the
   bot card was duplicated rather than shared. The tab already showed the generated
   secret once, but the deeper page needs the same guarantee and an explicit
   non-cacheable response.
2. Protection changes were written to `core.ProtectionLog`, but readers could only
   see the current protection rows (`Special:ProtectedPages`). There was no
   chronological log with old→new levels, expiry state, performer and reason.
3. Protectors and page watchers were never told that a time-limited protection was
   about to expire or had expired. A notice needs a deduplication record so a cron
   sweep can run repeatedly without spamming recipients.

The existing constraints stay in force: writes go through services, page visibility
must not leak suppressed/deleted material, secrets are displayed once, and the user
app owns account self-service while special pages orchestrate existing services.

## Decision

1. **Dedicated, owner-scoped bot-password page.** `GET/POST
   /special/bot-passwords/` (`wiki-special-bot-passwords`) lists, creates and
   revokes only the signed-in user's credentials. There is no target parameter.
   Creation requires `user.bot`; listing and revocation remain available after the
   right is removed so an owner can always clean up automation credentials. The
   canonical MediaWiki alias `/wiki/Special:BotPasswords` redirects to it, matching
   the `Special:AllMessages` alias.
2. **One bot card, two hosts.** The bot-password card is a shared template
   (`webui/_bot_credentials.html`) included by both preferences (`section=tokens`)
   and the special page. The partial receives its create/revoke URLs and hidden
   form fields from the host view. Preferences link to the full page; the full page
   links back to API-token management.
3. **Secret handling.** Creation renders the generated secret on the direct POST
   response with `Cache-Control: no-store`. It is never redirected, stored in the
   session, written to a message, or placed in a log; only the password hash is
   persisted. Every mutation form carries a CSRF token, and an enforced-CSRF test
   proves an unauthenticated mutation is rejected before the service runs.
4. **Declarative protection log.** A new `protection-log` listing is registered in
   `apps.special.services.catalog.pages`; no new URL or bespoke view is needed. It
   renders page, action, old level → new level, cascade, expiry, performer, reason
   and time. Filters cover page title (normalized partial match), action, new level,
   expiry state (`indefinite`, `expired`, `active`, `soon`) and performer. The query
   applies `apply_visibility(..., lookup="page")` and excludes soft-deleted pages,
   so suppressed and deleted protection history does not leak. `soon` uses
   `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`.
5. **`user.ProtectionExpiryNotice` dedupe rows.** One row per
   `(protection, kind, expires_at, user)` records a successful send. The protection
   and user foreign keys cascade. Including `expires_at` in the key means changing a
   protection to a new date produces a new notice instead of being silently
   suppressed.
6. **Sweep service and command.** `apps.user.services.protection_notifications.
   notify_protection_expiry()` scans non-null protection expiries, classifies them
   as `expired` (`expires_at <= now`) or `soon`
   (`now < expires_at <= now + warning_days`), and messages the protector plus the
   page's watchers. Recipients must be active, not deleted, have a confirmed
   address, and not have `UserPreferences.email_allow=False`; missing preference
   rows use the model default (allowed). The sweep skips soft-deleted or suppressed
   pages (including a suppressed current revision) so a hidden title cannot leak by
   email, and it is a no-op when email is disabled. Delivery errors are logged and counted as `failed`
   without writing a dedupe row, so a later run retries. The command
   `manage.py notify_protection_expiry [--days N]` prints `sent/skipped/failed`.
7. **Configuration and links.** `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS` defaults to
   7. Emails link to the page and the protection-log listing through
   `DJANKI_SITE_URL`; the mail helper follows the new-device notice pattern
   (explicit caller-side dedupe, failures raised to the sweep and logged there).
8. **Migration.** `user.0011_protection_expiry_notice` creates the dedupe model and
   depends on `user.0010_tokens_from_authtoken` and `core.0011`. No core migration is
   created.

## Consequences

- Users get a stable `Special:BotPasswords` address that works with MediaWiki habits,
  while preferences keep a compact card. The secret-once and no-store guarantees are
  now shared by both hosts.
- Protection history is readable without a new endpoint or custom view, and the same
  visibility rules as the other listings apply.
- Cron operators get an idempotent notification command next to `sync_user_rights`.
  Repeated runs are cheap and produce accurate counts.
- The `soon`/`active` filters overlap by design: `active` means "not expired", while
  `soon` narrows that set to the configured warning window.
- Emails are plain text and site-default language, matching the existing account
  messages rather than adding per-recipient language rendering to cron.

## Rejected alternatives

- **A generic credentials table.** Bot passwords differ from API tokens in
  authentication scheme, lifetime and bot-right gating; one page plus one shared
  partial keeps those differences visible.
- **Showing the secret through the session/messages after a redirect.** That would
  place the plaintext secret in server-side session storage and logs; the direct
  response with `no-store` avoids it.
- **Notifying from the protection write path.** Emailing inside `protect_page()`
  would couple the write transaction to an external mail backend and fire on every
  expiry edit. A dedicated sweep is cron-friendly and testable.
- **A separate notice table without `expires_at` in the key.** Re-protecting a page
  to a new expiry would then reuse the old dedupe row and suppress the new warning.

## Follow-up

- The shared doc index rows (`docs/routes/index.md`, `docs/arch/decisions/index.md`,
  `docs/todo.md`, `docs/zh-Hans/**`, `CLAUDE.md`) are coordinator-owned and are
  reported separately for merge.
- The warning window and `soon` filter share one setting; a future change could
  expose per-wiki configuration through `SiteConfig`.
