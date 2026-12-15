# ADR 0078: Native governance UI instead of Django admin

Status: accepted (issue #27).

## Context

`/admin/` is retired by plan, but core governance had no native entry
points: site configuration, account lifecycle, manual redirects, additional
revision slots, operational maintenance actions and the three blacklists
were only reachable through the shell, environment variables or the API.

## Decision

- `/admin/` is **not** restored. Governance lives in permission-gated
  special pages backed by the existing services.
- A new `core.manage_site_config` permission (seeded to `sysop` and
  `bureaucrat`) gates `/special/site-config/` and
  `/special/binding-history/`. It covers the site name, anonymous reading,
  open registration, email enablement, autoconfirm thresholds and the
  blacklists.
- The title/username/spam blacklists gain DB-backed `SiteConfig` text
  fields (migration `core.0017`, seeded from the environment at migrate
  time). The DB layer is read fresh on every check, so UI edits apply to
  the next write with no restart. The environment layer remains unioned as
  an operator-owned floor the UI shows read-only and cannot remove.
- `/special/account-admin/` (`user.change_user_rights`) creates accounts
  for other people (bypassing closed registration), soft-deletes accounts,
  and revokes other users' API tokens, bot credentials and sessions.
  Secrets are never rendered.
- `/special/redirects/` creates/retargets/removes manual redirects through
  `apps.core.services.redirects`; `?redirect=no` shows and edits the source
  page itself. `/slots/{title}` lists every revision slot and adds, edits
  or removes additional named slots (`edit_page(remove_slots=...)`).
- The maintenance page gains search rebuild/push, CheckUser purge,
  watchlist/protection-expiry notifications, user-rights sync and session
  pruning, plus a Job/Outbox status panel for `core.import_data` holders.
- Finishing items: post-hoc revision-tag add/remove from history plus
  `/special/tag-audit/`, move title-swap in the move form, CheckUser event
  hide/unhide, plugin/hook diagnostics on `Special:Version` for site-config
  managers, `og:image` from the representative image, and new
  `suppress_page` / `set_revision_deleted` services with UI toggles.

## Consequences

- Group permission counts become `sysop: 16`, `bureaucrat: 3`.
- Blacklist checks do one small `SiteConfig` read per write-path check;
  pattern compilation stays cached by raw text.
- Every governance write goes through the ordinary services, so
  permission, protection, blacklist, hook, rate-limit and audit behaviour
  matches the API.
