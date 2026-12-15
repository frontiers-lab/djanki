# Core App

`apps/core` owns pages, revisions, content slots, title bindings, redirects, site
configuration and the write services. See the [project architecture](../../arch/project.md)
and [ADR index](../../arch/decisions/index.md).

## Content language

The main slot's `content_model` defaults to `markdown` (ADR 0015). `wikitext`
remains for MediaWiki compatibility. `css`, `js` and `json` are code-like main
models (ADR 0074): CSS/JavaScript are stored verbatim, JSON is parsed on every
write and stored as canonical JSON text. `edit_page` preserves the current model
and rejects a posted model change; `create_page` accepts any model in
`MAIN_CONTENT_MODELS`. Selecting a code model at creation requires
`core.edit_content_model`. Rendering dispatches on this field, and code models
are escaped rather than parsed as wikitext.

## Code and JSON main slots

`MAIN_CONTENT_MODELS` in `apps/core/constants.py` is the authoritative set:
`markdown`, `wikitext`, `text`, `json`, `css`, `js`. `CODE_CONTENT_MODELS`
(`json`, `css`, `js`) is the code-like subset; `TEXTUAL_CONTENT_MODELS` is the
prose subset.

`services/content.py` exposes two write helpers. `get_or_create_content()` keeps
the historical contract: a JSON value is a Python object that is serialized
canonically. `get_or_create_main_content()` is the editor-facing contract: a JSON
main slot receives its JSON source as a string, `canonicalize_main()` parses it,
rejects invalid input with `ContentValidationError`, and stores canonical text.
CSS and JavaScript are stored verbatim, so their source round-trips byte for
byte.

A page's main model is fixed at creation. `edit_page(content_model=...)` exists
only to reject a mismatched model with a clear error. Creating a page with a
code model requires `core.edit_content_model`; editing an existing code page is
an ordinary edit. In the `Djanki` namespace the existing `core.edit_interface`
gate still applies.

Code slots are never parsed as prose. `render_code_text()` emits escaped
`<pre><code>` with a model label; link and template projections skip code
models; tracking-category expansion receives empty text for them. Search keeps
the title but omits the source body and snippet. The trusted
`Djanki:Common.css`/`Common.js` injection path reads the stored text directly and
is unchanged. See [ADR 0074](../../arch/decisions/0074-codeeditor-content-models.md).

## Models

| Model | Purpose |
| --- | --- |
| `Content` | Immutable canonical content, deduplicated by `(content_model, sha1)` |
| `Revision` | One edit; global `id` is the revid, `(page, page_rev_number)` unique |
| `RevisionSlot` | Named content role in a revision: `main` or `properties` |
| `Page` | Namespace, current revision, revision counter, redirect target, flags |
| `PageProtection` | Current structured protection per page/action with expiry |
| `ProtectionLog` | Append-only protection level change history |
| `TitleBinding` | Rebuildable title projection with release history |
| `LinkBinding` | Rebuildable `[[...]]`/`{{...}}` reference projection, resolved against active titles |
| `ExternalLinkBinding` | Rebuildable absolute-URL projection with release history |
| `SiteConfig` | Singleton for site name, anonymous read, open registration, email switch, autoconfirm thresholds and site-level permissions |
| `ParagraphLock` | Exclusive paragraph editing lock anchored to paragraph content |
| `MergeProposal` | Auto-generated paragraph merge result pending editorial review |
| `MergeProposalItem` | One paragraph change inside a proposal, with its review decision |
| `ChangeTag` | Site-managed tag definition: unique slug, display name, description, active flag |
| `RevisionTag` | One tag applied to one revision, with the applying actor and time |
| `InterwikiPrefix` | Case-insensitively unique prefix mapping to an absolute URL template containing `$1` |
| `OutboxEvent` | Transactional outbox row with a versioned delivery envelope |
| `Job` | Persistent background job with payload, state, attempts and exponential backoff |

A revision always has exactly two slots. Unchanged slots reuse the previous `Content`
row, so a property edit does not duplicate text and a text edit does not duplicate the
properties JSON.

## Services

| Module | Public functions |
| --- | --- |
| `services/blacklists.py` | `check_title_allowed`, `check_property_titles_allowed`, `check_content_allowed`, `is_username_blacklisted`, `extract_external_urls`, `invalid_blacklist_lines` — DB + environment title/username/spam blacklists (ADR 0041/0078) |
| `services/site_config.py` | `update_site_config` — validated, permission-gated singleton updates incl. DB blacklists (ADR 0078) |
| `services/redirects.py` | `set_manual_redirect`, `remove_manual_redirect` — manual redirect create/retarget/remove (ADR 0078) |
| `services/rate_limits.py` | `check_rate_limit`, `load_rate_limits`, `rate_limits_exempt` — cache-backed per-action write limits (ADR 0061) |
| `services/content.py` | `canonicalize`, `canonicalize_main`, `get_or_create_content`, `get_or_create_main_content`, `validate_properties`, `default_properties` |
| `services/revisions.py` | `create_revision`, `get_revision_state`, `resolve_revision`, `edit_conflict` |
| `services/pages.py` | `create_page`, `edit_page`, `delete_page`, `restore_page`, `suppress_revision` |
| `services/nuke.py` | `nuke_preview`, `nuke_delete` — case-insensitive title-prefix mass deletion (ADR 0043) |
| `services/replace_text.py` | `preview_text`, `apply_replacements`, `replace_text` — bounded literal/regex replacement across current page text (ADR 0066) |
| `services/protection.py` | `protect_page` (re-exported from `services.pages` for compatibility) |
| `services/titles.py` | `sync_title_bindings`, `resolve_title`, `rebuild_title_bindings` |
| `services/links.py` | `sync_link_bindings`, `rebuild_link_bindings` |
| `services/gc.py` | `gc_unreferenced_content` |
| `services/moves.py` | `move_page` (rename, redirect, swap), `merge_history` (re-parent a source prefix onto a destination, then delete the source; ADR 0058) |
| `services/paragraphs.py` | `split_paragraph_segments`, `join_segments`, `apply_paragraph_ops`, `three_way_merge`, `hunks_from_ops` |
| `services/locks.py` | `claim_paragraph_lock`, `release_paragraph_lock`, `active_paragraph_locks`, `locked_paragraph_conflicts` |
| `services/proposals.py` | `submit_paragraph_edit`, `decide_merge_proposal`, `apply_merge_proposal`, `withdraw_merge_proposal` |
| `services/patrol.py` | `patrol_revision`, `author_is_autopatrolled` — revision patrol |
| `services/rollback.py` | `rollback_page` — revert one user's consecutive edits (ADR 0031) |
| `services/tags.py` | `resolve_tags`, `define_change_tag`, `set_change_tag_active`, `apply_revision_tags`, `remove_revision_tags`, `seed_builtin_change_tags` — change tags (ADR 0026) |
| `services/interwiki.py` | `validate_interwiki_prefix`, `validate_interwiki_url_template`, `add_interwiki_prefix`, `update_interwiki_prefix`, `delete_interwiki_prefix`, `interwiki_render_map`, `resolve_interwiki_url` — interwiki map (ADR 0048) |
| `services/parser.py` | `parse_wikitext`, `parse_markdown_facts`, `parse_cache`, `render_wikitext`, `WikitextParser` protocol — the parser boundary |
| `services/xml_export.py` | `select_export_pages`, `stream_export`, `export_xml` — MediaWiki XML export (ADR 0054) |
| `services/xml_import.py` | `parse_export`, `import_xml` — restricted MediaWiki XML import (ADR 0054) |
| `services/events.py` | `record_event`, payload builders — transactional outbox recording |
| `services/outbox.py` | `relay_outbox`, `resolve_sink`, `log_sink` — outbox delivery |
| `services/jobs.py` | `enqueue`, `claim_jobs`, `run_job`, `complete_job`, `fail_job`, `run_pending_jobs`, `register_job_handler`, `ping_job` — background job queue (ADR 0060) |
| `projections.py` | `register_projection_sync`, `register_projection_release`, `sync_projections`, `release_projections` — projection registry |
| `hooks.py` | `register_hook`, `dispatch_hook`, `emit_operation`, `apply_filters` — the domain façade over `common.hooks` (ADR 0020) |

Every public service is atomic and permission-checked. `base_revid` is mandatory for
edits, moves, deletes, restores and protection changes; a stale value raises the same
`edit_conflict` payload shape everywhere (built by `edit_conflict()`).
Successful core write commands return `WriteResult[T]`; expected failures continue to
raise typed domain exceptions, and callers unwrap the command value explicitly.
Revisions always contain `main` and `properties` slots, and may also include named
additional slots with any non-empty content-model identifier. Unchanged additional
slots are carried forward automatically; writes can create or replace them through
the REST `additional_slots` map.

A suppressed current revision is invisible to ordinary readers. Every write path
that would reuse it — `edit_page`, paragraph submission and application, paragraph
lock claims and title swaps — also requires `core.suppress_page`; otherwise an
editor could copy the hidden text into a new visible revision. Changing a current
revision's suppression resynchronizes content projections, so search and interface
messages stop serving the hidden text and resume when it is restored.

`create_revision()` calls the projection registry (`projections.py`) so titles and all
registered projections (categories, file usage, templates, links and search) are derived from the same
properties object in one transaction. See
[ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md).
Deleting a page releases both title and category bindings; restoring re-synchronizes
them and fails with `TitleConflict` if a title was taken.
Lifecycle hooks are typed action contracts in `common/hooks.py`; they run
synchronously inside the domain transaction in priority order, and a hook failure
rolls back the write. `apps.special` subscribes to the normalized `operation`
event to persist the unified operation log. Read/render boundaries also expose
`interface.text`, `render.html` and `search.query` filters (ADR 0020).

Phase E2 wires the typed service boundaries (hooks v1.1). `create_revision` runs
`revision.before_create` after the page lock and `base_revid` check and before any
row is written: a listener may transform the main text, properties or comment;
changed values are re-canonicalized and properties revalidated, and unchanged
values reuse the caller's `Content` rows. `revision.after_create` fires after
slots, the page pointer, tags and projections. `delete_page`/`restore_page` emit
`page.delete`/`page.restore` immediately before the mutation, `protect_page`
emits `protection.change` once per requested action, and the tag service emits
`tag.apply`/`tag.remove` only when rows are actually written or removed. A
before-action `HookVeto` becomes `HookVetoed` (an ordinary domain error) after
rolling the transaction back. See
[hooks-v1](../../contracts/hooks-v1.md) and
[ADR 0030](../../arch/decisions/0030-typed-hook-completion.md).

## Background job queue

`Job` and `services/jobs.py` add a persistent work queue (ADR 0060). This
**complements the transactional outbox rather than replacing it**: the outbox
delivers events to arbitrary sinks at least once, while a job records deferred
work that one worker executes and retries. Writers call
`enqueue(type, payload, run_after=None)` inside their existing
`transaction.atomic()` block, so a rejected write leaves no job and a committed
write always has one. Payloads are canonical JSON text with sorted keys, not a
`JSONField`, so they serialize identically on SQLite and PostgreSQL.

`claim_jobs(limit)` selects pending rows whose `run_after` is due, oldest first,
and transitions them to `running` with `attempts` incremented and `started_at`
set. On PostgreSQL the select uses `SELECT ... FOR UPDATE SKIP LOCKED`, so
concurrent workers skip locked rows; SQLite ignores row locks, so the claim falls
back to a lock-free candidate read plus a conditional `pending -> running`
update. Real row locking is verified by the PostgreSQL CI job. Handlers run
outside the claim transaction and receive only the decoded payload mapping.

`run_job(job)` treats an unknown type, corrupt payload JSON and any handler
exception as a failure. `fail_job` returns the job to `pending` with
`run_after = now + min(3600, 30 * 2 ** (attempts - 1))` seconds until `attempts`
reaches `max_attempts`, then marks it terminally `failed`; `complete_job` marks a
running job `done`. Both transitions are conditional on `running`, which makes a
duplicate completion or failure a no-op. One failing handler never stops the rest
of a pass.

Handlers are process-local and registered at startup. Core registers `ping` (a
no-op smoke handler); `apps.search` registers `search.reindex`, which calls
`push_page()` and is a no-op when `DJANKI_SEARCH_SERVICE_URL` is unset. Search
also subscribes to the synchronous `revision.after_create` hook emitted alongside
`revision.created`; it does **not** consume outbox rows, so the relay's
at-least-once retries cannot enqueue a second job for one revision.

Drain the queue from cron or a worker loop:

```bash
uv run python manage.py run_jobs --limit 100   # one bounded pass
uv run python manage.py run_jobs --once        # one job per invocation
```

The command is idempotent and prints `processed=... failed=... retried=...`.
A crashed worker leaves a row in `running`; recovery is currently a manual
`status` reset, and a lease/reaper is a follow-up.

`apps.abuse` is one of the listeners on these contracts: it registers
`revision.before_create` to evaluate administrator-defined abuse rules and a
paired `revision.after_create` to apply queued change tags. The listener returns
the draft unchanged, and with no enabled filters the ordinary revision path is
unchanged. A blocking match raises `AbuseFilterBlocked` (a
`ContentValidationError`) inside the revision transaction, so the revision, hit
counter and same-transaction log rows roll back together. See
[abuse](../abuse/index.md) and [ADR 0062](../../arch/decisions/0062-abuse-filter.md).

## Change tags

`ChangeTag` is the site-managed registry (unique slug `name`, optional
`display_name`/`description`, `active`, and the defining actor). `RevisionTag`
applies one tag to one revision with a `(revision, tag)` unique constraint and an
applying-actor snapshot. Built-in tags (`rollback`, `mw-undo`, `mw-manual-revert`,
`mw-replace`, `mw-blank`) are seeded by migration `0012`; reversing that migration
is a no-op because the same migration drops the `ChangeTag`/`RevisionTag` tables,
and a later forward run reseeds them. `manage.py seed_change_tags` reruns the same
idempotent helper.

`services/tags.py` owns the write path. `resolve_tags(names, actor=...)` validates
registry existence and (for application) active state and the
`core.apply_change_tags` permission, raising `unknown_tag` / `inactive_tag`.
`define_change_tag` and `set_change_tag_active` require
`core.manage_change_tags`. Page create/edit/move accept optional `tags` and write
`RevisionTag` rows inside the same transaction as slots; an invalid tag rolls the
whole revision back. Delete, restore and protection changes write no revision, so
they validate tags and record the names under `details.tags` in the operation log;
uploads do the same. `revision.created` carries an additive `tags` array. The
built-in `rollback`, undo and manual-revert implementations can therefore tag the
revision they create without a second write. Tag deletion with existing
applications is deliberately deferred (`RevisionTag.tag` is `PROTECT`).

Tag definitions are managed through three front ends added by
[ADR 0034](../../arch/decisions/0034-tag-administration.md): `Special:Tags` at
`/special/tags/`, the REST `/api/v1/tags/` endpoints, and MediaWiki
`action=query&list=tags`. All three call `define_change_tag` and
`set_change_tag_active`; there is no second write path. The registry lists usage
counts, definer snapshots and definition time, and deactivation keeps every
historical `RevisionTag` row. Reads need `core.read`; definitions and state
changes need `core.manage_change_tags`.

## Interwiki prefix map

`InterwikiPrefix` is the site-managed equivalent of MediaWiki's interwiki table
([ADR 0048](../../arch/decisions/0048-interwiki-map.md)). A prefix is unique
case-insensitively through a `Lower("prefix")` constraint, is limited to
`[A-Za-z0-9_-]{1,64}`, and its `url_template` must be an absolute `http`/`https`
URL containing `$1`. `is_local` and `language` are registry metadata; they do not
change rendering.

`services/interwiki.py` owns validation, writes and lookup. Every write requires
`core.edit_interface`, runs atomically, records `interwiki.added`,
`interwiki.updated` or `interwiki.deleted` in the operation log, and invalidates
the renderer cache. `interwiki_render_map()` returns the cached
`casefold(prefix) -> url_template` mapping used by the renderer; the renderer
never queries the database. `resolve_interwiki_url(prefix, target)` applies the
shared substitution rule: spaces become underscores, reserved characters are
URL-quoted with `/` kept, and a `#fragment` is preserved.

Parse-v1 facts deliberately stay unchanged: parse facts are persisted at revision
time while the registry is mutable configuration, so `[[w:Foo]]` may still appear
as an internal link fact. The renderer is the only place that consults the
registry, and unknown prefixes keep the ordinary internal-link behaviour.

## Revision patrol

`Revision` carries `patrolled`, `patrolled_by`/`patrolled_by_name` and `patrolled_at`.
`Page` owns two permissions: `core.patrol_revision` (mark edits reviewed) and
`core.autopatrol_revision` (the author's edits are created pre-patrolled).
`services/patrol.py` exposes `patrol_revision(revision_id, actor, patrolled=True)` and
`author_is_autopatrolled(author)`; `create_revision()` sets the patrol fields when the
author holds the autopatrol right. Patrol writes a `page.patrolled` operation-log row
and is exposed by `POST /api/v1/revisions/{lookup}/patrol`, MediaWiki `action=patrol`
and the recent-changes "mark patrolled" button.

`SiteConfig.autoconfirm_age_days` and `autoconfirm_edit_count` set the thresholds used
by `apps.user.services.autoconfirm`. `SiteConfig.email_enabled` switches confirmation,
reset and user-to-user email off without touching the mail backend.

## Rollback

`services/rollback.py::rollback_page(page_id, actor, target_user, base_revid,
summary="")` implements MediaWiki-style rollback (ADR 0031). It requires
`core.rollback` (Page permission, seeded to `sysop`, mapped to the MediaWiki
`rollback` right) plus the ordinary `edit` checks, so blocks, deletion,
interface-namespace rules and edit protection behave exactly like a save.

The current revision must be authored by the target account. The service walks
back over the target's newest contiguous revisions and creates one new revision
that reuses the `main`, `properties` and additional slot `Content` rows of the
revision immediately before the run. If another editor saved after the target's
run, or the run reaches the first revision, it raises `rollback_error` instead of
guessing. A stale `base_revid` raises the standard `edit_conflict`.

The new revision carries the `rollback` change tag, is bot-flagged when the
performer holds `user.bot`, and is recorded in the unified operation log as
`page.rolled_back` (new revid, target account, reverted revids, tags). The typed
`rollback.perform` action runs through `emit_rollback_performed()` in the same
transaction. REST `POST /api/v1/pages/{id}/rollback`, MediaWiki
`action=rollback` and the history/recent-changes forms all call this service.

## Nuke mass deletion

`services/nuke.py` implements Nuke-style bulk deletion (ADR 0043). The matching
surface is a case-insensitive **prefix**, not a regular expression: the pattern
is NFC-normalized, `_` is folded to a space, whitespace runs collapse, and the
result is case-folded before `TitleBinding.normalized_title__startswith` is
applied. Only active primary titles (`is_primary=True`, `released_at IS NULL`)
in the selected namespace match, so a deleted page drops out automatically when
its title binding is released. Results are newest-page-first, capped at 100 by
default and clamped to 1–500.

`nuke_preview()` requires `core.delete_page` up front and returns an item per
match with `deletable` and a `skip_reason`. A page is skipped when it is
deleted, the page or its current revision is suppressed, it has no current
revision, its effective edit protection (including cascaded levels) exceeds the
performer's group, or `can(user, "delete", page)` fails (delete protection,
MediaWiki namespace without `core.edit_interface`, or a partial block).
`nuke_delete()` re-runs the same preview, optionally narrows it to explicit
`page_ids`, and calls `delete_page()` once per page with the page's current
revision as `base_revid`. Each call keeps its own transaction, so an expected
domain failure on one page (stale revision, new protection, hook veto, newly
denied permission) is recorded for that page and the run continues; earlier
successful deletions stay committed. Every page writes its ordinary
`page.deleted` row, and a successful batch also writes one `page.nuked`
operation-log summary with counts and the prefix (no titles or ids, so readers
without the deleted-content right cannot learn what was removed).

## ReplaceText-style bulk replacement

`services/replace_text.py` implements MediaWiki ReplaceText-style bulk editing
(ADR 0066). `preview_text()` scans the current revision's `main` slot of every live
page, optionally filtered by namespace or active category membership, and returns
one item per matching page with the occurrence count and an 80-character context
excerpt. Matching is literal (with the search escaped, so metacharacters are not
special) or a Python regular expression, and case-insensitive unless "match case"
is requested. The replacement is verbatim in literal mode and a Python replacement
template (`\1`, `\g<name>`) in regex mode.

A run inspects at most 500 pages (default 100), accepts at most 500 search
characters and 1,000 replacement characters, and refuses to rewrite a page with
more than 1,000 matches (`skip_reason="too_many_matches"`). `preview_text()` and
`apply_replacements()` require `core.edit_page`; each page is checked with
`can(..., "edit")` and `can_reuse_current_content()`, so a protected, suppressed or
blocked page is reported with `replaceable=False` and `skip_reason="permission"`
instead of being attempted. The preview never writes.

`apply_replacements()` reloads each selected page and calls `edit_page()` once per
page with the previewed revision id as `base_revid`, the supplied summary, optional
minor flag and change tags. A page that changed after the preview fails with the
standard `edit_conflict`; every page keeps its own transaction, so expected
failures are isolated while successful edits stay committed. Each page writes its
ordinary `page.edited` operation-log row. `replace_text()` is a convenience wrapper
that previews and immediately applies. The browser surface is described in the
Web UI docs; there is no REST endpoint yet.

## XML export and import

`services/xml_export.py` and `services/xml_import.py` implement a deliberately small,
MediaWiki-compatible XML interchange subset (ADR 0054). The exporter writes
`<mediawiki xmlns="http://www.mediawiki.org/xml/export-0.10/" version="0.10">`
with `<siteinfo>` (`sitename`, `base`, `generator`, `case`) and one `<page>` per
selected page. Each page carries `<title>`, `<ns>`, `<id>` and one `<revision>` per
exported revision with `<id>`, optional `<parentid>`, `<timestamp>`,
`<contributor>` (`<username>`/`<id>` or `<ip>`), `<comment>`, optional `<minor>`,
`<model>`, `<format>`, `<text bytes="..." xml:space="preserve">` and `<sha1>`.

Selection is by explicit titles (resolved through active `TitleBinding` rows
without following redirects), by case-insensitive title prefix in one namespace,
or both, capped at 1–1000 pages (default 100). The current revision is exported
by default; `history=True` exports every revision oldest first. Suppressed and
deleted revisions are omitted unless the caller holds `core.suppress_page`, and
pages the caller cannot read are dropped during selection and re-checked while
streaming. `stream_export()` is the streaming entry point used by the browser;
`export_xml()` is a convenience wrapper for small documents and tests.

The importer accepts only that subset: UTF-8/UTF-16 input, a `<mediawiki>` root
version 0.10 or 0.11, one or more `<page>` elements, and one or more `<revision>`
elements. For each page it selects the revision with the greatest `<timestamp>`
(document order breaks ties) and imports only that revision. Models are limited
to `wikitext`, `markdown` and `text`; `<format>` and `<sha1>` are ignored. A
missing `<model>` means `wikitext`, matching old MediaWiki exports. Comment,
timestamp and contributor are preserved where the model supports them: the
revision is written through the ordinary page service as the importing account
(so edit permission, protection, blocks, blacklists and hooks apply per page),
then its header is attributed to the contributor by username when that account
exists, otherwise kept as an anonymous name or IP.

Conflict policies are `no_overwrite` (the default; also accepted as the
MediaWiki spelling `createonly`) and `overwrite`. `assign_free_titles=True`
derives `Title (imported)`, then `Title (imported 2)` and so on when a title is
taken, instead of skipping the page. Duplicate titles inside one document are
reported after the first occurrence. A dry run parses and evaluates every page
without writing.

Safety limits are enforced before and after parsing: 10 MiB per document, 200,000
elements, depth 64, 1,000 pages, 5,000 revisions per page, and 2 MiB of UTF-8
per imported text slot. `<!DOCTYPE` and `<!ENTITY` declarations are rejected
before `xml.etree.ElementTree` sees the document, so external entities and
internal entity expansion ("billion laughs") cannot be triggered. ElementTree is
never configured to resolve external entities.

Known limitations:

- Only the latest revision of each page is imported; revision history is not
  recreated.
- Files, images, templates outside the main slot, page restrictions and move
  logs are ignored; the properties slot is rebuilt from the imported text.
- An existing page's main content model cannot be changed by import. An import
  whose `<model>` differs from the current page is reported as an error.
- Import is single-document and synchronous; large wikis should split exports
  into multiple uploads under the page and byte ceilings.

## Block evaluation

`permissions.py` exposes `block_restriction(user, action, page, *, title, namespace,
title_key)` and consults it from `can()`/`require()` before the normal global,
object-level and protection checks. Reads are not restricted by a block.

A block with no `BlockRestriction` rows is sitewide and keeps the ADR 0029 behaviour:
every non-read action is denied, `send_email` is governed by `noemail`, and the
own-`User talk:` edit exception applies when every active block sets
`allow_usertalk`. A sitewide block overrides partial ones. Otherwise the active
partial restrictions are unioned: an `action` restriction matching the permission
action, a `page` restriction matching the canonical title key, or a `namespace`
restriction matching `page.namespace` denies the action. On the creation path
(`page=None` plus a supplied title/namespace/key) `edit` also matches `edit` and
`create` restrictions, and page/namespace restrictions are compared with the intended
title. `send_email` is denied by `noemail` or an `email` action restriction.
`allow_usertalk` still requires unanimity across every active block. Active blocks and
their restrictions are prefetched once per check. `can_view_hidden_users(user)` and
`can_view_hidden_block(user, block)` gate `hide_user` redaction, with the target always
seeing its own block. See [ADR 0035](../../arch/decisions/0035-partial-blocks.md).

`permissions.denial(user, action, page, *, title, namespace, title_key)` mirrors
`can()` and returns an `AccessDenial(reason, required_level, block)` for browser
error pages: `anonymous`, `inactive`, `blocked`, `permission`, `interface`,
`deleted`, `protection`, `cascading` or `read`. `can()` keeps its bool contract
and query shape; the explanatory lookup runs only after a browser view has
decided to render an error. Direct protection is distinguished from protection
inherited through `cascading_protection_levels()`, and a blocked denial carries
the active block row. See [ADR 0071](../../arch/decisions/0071-permission-errors-and-subsequent-ip-autoblocks.md).

## Structured protection

`PageProtection` has one row per `(page, action)`, a nullable `expires_at`, and a
`cascade` flag. Cascading protections propagate through the template app's
`TemplateBinding` projection, including nested transclusions (bounded to ten hops).
`Page.protection_level(action)` returns the active level or `open`.
`ProtectionLog` records every level/expiry change with actor, reason and current
revision. `services/protection.py::protect_page()` validates actions and levels,
requires `core.protect_page`, and updates rows + logs atomically. There is no
free-form `Page.protection` JSON field anymore. Which group each level requires is
data (`permissions.LEVEL_REQUIREMENTS`), not an inline branch.

## Deleted-page resolution and revision visibility

Deleting a page releases its `TitleBinding` rows, so `resolve_title()` no longer
finds it. `selectors.find_deleted_page(raw_title)` normalizes the requested title,
walks the released binding history and returns the newest row whose page is still
soft-deleted. The browser undelete route uses it to resolve the page id and
current revision before calling `restore_page()`; callers must check the restore
permission before exposing the result. Restoring re-synchronizes titles and
projections and can still fail with `TitleConflict` if another page has claimed a
title in the meantime.

`suppress_revision()` accepts optional `base_revid` and `reason` in addition to
`revision_id`, `author` and `suppressed`. When `base_revid` is supplied it must
match the page's current revision, and a mismatch raises the standard
`edit_conflict`; the browser and REST suppression routes pass the current revision
themselves. Suppressing or restoring the current revision re-synchronizes content
projections, while historical revisions only change their visibility flag. The
revision visibility event records the optional reason. Permission checks still use
`require(author, "suppress", revision.page)`, so `core.suppress_page`, page
protection, blocks and deleted-page rules all apply.

## Titles and URLs

`properties.titles` is the source of truth:

```json
{"schema": 1, "titles": {"primary": "Main Page", "aliases": ["Home"]}}
```

- The primary title drives the canonical URL and heading.
- An alias resolves to the page; the web layer should 301 to the primary title.
- A redirect page is a regular `Page` with `redirect_target`; its title is bound
  normally. `create_page` and `edit_page` synchronize the pointer with
  `properties.redirect` inside the write transaction, so removed redirects clear it.
- Removing or changing a title releases the binding; it is never deleted. Query
  `TitleBinding` for the complete history.
- Title normalization is Python-side: NFC, underscores/spaces, whitespace collapse,
  the namespace's first-letter or case-sensitive rule, and a `casefold()` uniqueness
  key limited to 255 characters and 255 UTF-8 bytes. The byte limit is checked
  independently of the character limit.

### Namespace registry

Built-in namespaces can be extended or overridden in settings with
`DJANKI_NAMESPACES`, keyed by non-negative namespace ID. Each entry must define a
unique `name` and a `case` rule (`first-letter` or `case-sensitive`); even namespace
IDs are paired with the next odd ID as their talk namespace when both are registered.
An entry may also declare an optional `aliases` list of extra accepted prefixes; the
canonical `name` is still what the UI displays. For example:

```python
DJANKI_NAMESPACES = {
    100: {"name": "Portal", "case": "first-letter", "aliases": ["Portals"]},
    101: {"name": "Portal talk", "case": "case-sensitive"},
}
```

Namespace 8 is canonically `Djanki` and namespace 9 `Djanki talk` (ADR 0055). The
legacy `MediaWiki`/`MediaWiki talk` prefixes are built-in aliases: they parse to
the same IDs and titles canonicalize to `Djanki:Foo`, but they are never displayed.
The registry feeds title-prefix parsing, case normalization, namespace validation and
`GET /api/v1/namespaces/`; registry entries include the `aliases` array.

## Title, username and spam blacklists

`services/blacklists.py` implements the MediaWiki TitleBlacklist/SpamBlacklist
equivalents (ADR 0041, DB layer ADR 0078). Patterns come from two unioned
layers: the `SiteConfig` text fields edited at `/special/site-config/`
(read fresh per check, effective immediately) and the environment settings
below, which remain an operator-owned floor. Each holds one case-insensitive
regular expression per line; blank lines and lines starting with `#` are
ignored, and matching uses `search` semantics (anchor with `^`/`$` for an
exact match):

| Setting | Checked value | Where enforced |
| --- | --- | --- |
| `DJANKI_TITLE_BLACKLIST` | normalized full title, including namespace prefix | `create_page` (primary and aliases), `edit_page` when properties are submitted, `move_page` |
| `DJANKI_USERNAME_BLACKLIST` | requested account name | `register_user` |
| `DJANKI_SPAM_BLACKLIST` | external http(s) URLs in new main-slot text | `create_page`, `edit_page` |

Title and spam checks live in the write services, so the REST API, the
MediaWiki adapter and the browser all inherit them; views stay thin. A title
rejection raises `TitleBlacklisted` (`title_blacklisted`), a subclass of
`InvalidTitle`; a username rejection raises `UsernameBlacklisted`
(`username_blacklisted`), a subclass of `InvalidRegistration`; a spam rejection
raises `SpamDetected` (`spam_detected`), a subclass of
`ContentValidationError`. The existing browser form handlers and the API
`DomainError` envelope therefore report all three without extra branches.

Spam scanning extracts bare `http(s)://` URLs and the targets of Markdown links
and Wikitext `[url label]` links from the supplied text only. Internal
`[[...]]` links carry no scheme, so they are never matched; unchanged slots and
historical revisions are never rescanned. Each distinct settings value is
compiled once and cached. Patterns are trusted operator configuration: keep
them linear-time and avoid nested quantifiers, because Python's regex engine
has no match timeout.

## Rate limits

`services/rate_limits.py` implements MediaWiki-style `$wgRateLimits` for
write actions (ADR 0061). `DJANKI_RATE_LIMITS` is empty (limiting disabled) or a
mapping from action to actor class to `[count, window_seconds]`:

```bash
DJANKI_RATE_LIMITS='{"edit": {"user": [10, 60], "newbie": [5, 60]}, "move": {"user": [3, 60]}, "upload": {"user": [5, 60]}, "register": {"ip": [5, 3600]}}'
DJANKI_RATE_LIMITS='edit:user=10/60;edit:newbie=5/60;register:ip=5/3600'
```

The JSON object and the compact `action:actor=count/window` form separated by
`;` are equivalent. The window is **seconds** and is a fixed window: the counter
is keyed by action, actor class, identity and the current window number, so the
first request after a boundary starts a fresh count. Malformed entries are logged
and ignored rather than breaking the write path.

| Actor class | Identity | Used by |
| --- | --- | --- |
| `user` | user id | signed-in actions |
| `newbie` | user id | signed-in accounts below the site's `autoconfirm_age_days` or `autoconfirm_edit_count`; falls back to the `user` rule when no `newbie` rule is configured |
| `anon` | request IP | anonymous page writes |
| `ip` | request IP | `register` |

`check_rate_limit(action, actor, request_ip=None)` increments the counter and
raises `RateLimited` (`ratelimited`, HTTP 429, details `action`, `actor`,
`limit`, `window`, `retry_after`) once the count exceeds the rule. A missing
action rule, an absent actor class, an anonymous request without an IP, or an
active `rate_limits_exempt()` context is a no-op.

Enforcement lives in the write services so every surface inherits it: `edit` in
`create_page` / `edit_page`, `move` in `move_page` / `move_file`, `upload` in
`upload_file` (create and new versions), and `register` in `register_user`.
Internal writes that belong to an outer action are wrapped in
`rate_limits_exempt()`: the redirect page created by a move and the description
page created by an upload do not consume an extra `edit` token, and a bulk XML
import does not consume one token per imported page. Counters use Django's
configured cache (`LocMemCache` by default), never the database, so the feature
adds no model, migration or dependency.

## Revision identity

- `Revision.id` — global revid, MediaWiki-compatible.
- `Revision.slug` — `p{page_id}-r{page_rev_number}` for readable permalinks.
- `Revision.parse_slug()` parses the slug; lookups verify both fields.

## Paragraph editing, locks and merge proposals

Paragraph-level editing complements the full-page channel (see
[ADR 0013](../../arch/decisions/0013-paragraph-locks-and-merge-proposals.md)):

- `services/paragraphs.py` is pure text machinery: lossless paragraph segmentation
  (blank-line runs and heading lines split blocks), rebuild-from-ops, and a
  paragraph-level diff3 (`three_way_merge`) that accepts the submitter's declared
  hunks directly (`hunks_from_ops`) so independent adjacent changes never coalesce.
- `services/locks.py` manages `ParagraphLock` rows: content-anchored (base revid +
  paragraph SHA-1), TTL-capped, lazily voided when expired or when the paragraph text
  changes. `submit_paragraph_edit` and `apply_merge_proposal` reject modify/delete
  targets covered by someone else's live lock; insertions are never blocked.
- `services/proposals.py` submits paragraph edits: a current base lands a revision
  immediately, a stale base merges three-way into the current text and — by default —
  stores the per-paragraph result as a pending `MergeProposal` for later editors to
  adopt/reject per paragraph. `apply=True` with zero conflicts auto-merges instead.
  Application re-anchors adopted paragraphs onto the current text by content,
  reporting overrides (rewritten in place) and skips (paragraph deleted).
- Paragraph operations apply to textual `main` slots only; the full-page
  `edit_page` channel is not subject to paragraph locks.

New domain errors: `paragraph_locked` (409), `merge_proposal_not_found` (404),
`invalid_merge_proposal_state` (409).

## Management commands

- `rebuild_title_bindings [--check]` — rebuild the title projection from current
  revisions.
- `rebuild_link_bindings [--check]` — rebuild `LinkBinding` and
  `ExternalLinkBinding` rows from every current revision and report drift.
- `seed_change_tags` — idempotently create the built-in change tags. The same
  helper runs in migration `0012_change_tags`.
- `gc_content [--check] [--batch-size N]` — delete `Content` rows that no revision
  slot references and report reclaimed bytes. Referenced rows are never touched
  (`RevisionSlot.content` is `on_delete=PROTECT`).
- `relay_outbox [--limit N] [--sink dotted.path]` — deliver pending
  `OutboxEvent` rows to the sink (default `DJANKI_OUTBOX_SINK`, which logs JSON),
  mark them delivered, and record failures for retry. The envelope is
  [events-v1](../../contracts/events-v1.md); delivery is at least once and keyed
  by the event UUID.

## Tests

```bash
uv run pytest apps/core/tests -q
```

Tests cover slot invariants, content deduplication, stale `base_revid` rollback,
titles/aliases and release history, moves/redirects/swaps, delete/restore, structured
protection and expiry, blocked editors, rebuild idempotency, change tags
(application, permission denial, inactive/unknown rollback and operation-log
details), and MediaWiki-style rollback (single/contiguous runs, protection, blocks,
deleted pages, bot flag, tag/log/hook output and query budget). Bulk text
replacement (literal/regex matching, case sensitivity, namespace/category filters,
dry runs, per-page isolation and `base_revid` conflicts) is covered by
`test_replace_text.py`. Paragraph machinery
is covered by `test_paragraph_merge.py` (segmentation + diff3), `test_paragraph_locks.py`
(lock lifecycle) and `test_merge_edits.py` (submission, review, application).
