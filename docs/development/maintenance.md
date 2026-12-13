# Maintenance scripts

Django management commands are Djanki's maintenance scripts. They run with system
authority, outside the browser permission checks, and are safe to rerun when the
command is idempotent. The browser's `Special:Maintenance` page covers projection
rebuilds; the commands below cover account bootstrap and the operational jobs that
must run from a shell.

## System accounts

Two inactive accounts mirror MediaWiki's system identities:

| Account | Purpose |
| --- | --- |
| `Maintenance script` | Actor for unattended grants, rebuilds and bootstrap work. Cannot log in. |
| `MediaWiki default` | Actor for default/installer content. Cannot log in. |

```bash
uv run python manage.py ensure_system_users
```

The command creates both with unusable passwords and no groups. If a real active
account already holds one of the names, it is left untouched; the command reports
whether the account is active.

## Bootstrap and promotion

```bash
# Repair an existing wiki that has users but no bureaucrat.
uv run python manage.py bootstrap_bureaucrat

# Create or promote an account (MediaWiki createAndPromote.php equivalent).
uv run python manage.py create_and_promote "Admin" \
  --password "a-long-password" --bureaucrat --sysop --reason "initial admin"
```

`bootstrap_bureaucrat` promotes the oldest active, non-deleted account when no active
bureaucrat exists. `create_and_promote` creates an account (password required) or
updates an existing one, and can grant `--bureaucrat`, `--sysop`,
`--interface-admin`, `--suppress` and `--bot`. On an empty wiki the first account is
also promoted to bureaucrat automatically, and the first self-registered account
receives bureaucrat in `register_user`.

Grants made by either command are attributed to `Maintenance script` in
`GroupGrant.granted_by_name`; the low-level `grant_group` write is used because a
maintenance script has no session and no `change_user_rights` permission.

## Permission tiers

- Administrators (`sysop`) manage ordinary groups (currently `bot`).
- Bureaucrats manage every assignable group, including `sysop`, `bureaucrat`,
  `interface-admin` and `suppress`.
- The service enforces the tier; `Special:UserRights` also filters the choices.
- Self-changes and removing the last active bureaucrat are refused.

## MediaWiki mapping

| MediaWiki maintenance script | Djanki command |
| --- | --- |
| `maintenance/createAndPromote.php` | `manage.py create_and_promote` |
| `maintenance/update.php` | `manage.py migrate` |
| `maintenance/runJobs.php` | `manage.py run_jobs` (background job queue) and `manage.py relay_outbox` (event delivery) |
| `maintenance/rebuildRecentChanges.php` | `manage.py rebuild_link_bindings` / `rebuild_title_bindings` |
| `maintenance/populateCategory.php` | `manage.py rebuild_category_bindings` |
| `maintenance/rebuildSearchIndex.php` | `manage.py rebuild_search_index` / `push_search_index` |
| `maintenance/rebuildFileCache.php` | `manage.py rebuild_file_usage` |
| `maintenance/rebuildLocalisationCache.php` | `manage.py extract_interface_messages` / `rebuild_interface_messages` |
| `maintenance/rebuildTemplates.php` | `manage.py rebuild_template_bindings` |
| `maintenance/deleteOldRevisions.php` | `manage.py gc_content` (content GC, not a revision-deletion equivalent) |

`manage.py sync_user_rights` applies expiring grants; run it from cron or a timer.
`manage.py run_jobs` drains the persistent background job queue (ADR 0060) in one
bounded pass (default 100 jobs); `--once` processes a single job per invocation.
It reports `processed`, terminal `failed` and `retried` counts and is safe to rerun.
`manage.py relay_outbox` remains the separate at-least-once event delivery pass.
`manage.py seed_groups` restores the seeded group and permission sets. The same
rebuild actions are available at `/special/maintenance/` for interface
administrators who prefer the browser.
