# 2026-12-13 Deferred Follow-up Program

**Goal:** close the highest-value deferred items recorded in `docs/todo.md` and
`docs/arch/mw-feature-survey.md`, end to end (models, services, REST, MediaWiki
adapter, web UI, i18n, tests, docs, ADRs).

**Status:** in progress. Each workstream owns an isolated file set and one ADR.

## Global constraints

- Python >= 3.12; SQLite and PostgreSQL must both be valid (no SQLite-only SQL).
- All writes go through `apps/*/services/` inside `transaction.atomic()`; services
  enforce permissions; views stay thin.
- Every public function has a docstring; every feature updates `docs/apps/<app>/index.md`
  and writes an ADR under `docs/arch/decisions/`.
- ruff + black line length 100; `mypy apps config` must pass; migrations formatted.
- New user-facing strings use `{% ui %}` / `gettext_lazy`; add zh_Hans entries and
  run `extract_interface_messages`.
- Do **not** edit shared index files in a parallel workstream: `docs/todo.md`,
  `docs/routes/index.md`, `docs/arch/decisions/index.md`, `docs/zh-Hans/**`,
  `CLAUDE.md`. The coordinator applies those rows after merging.
- Use `.venv/bin/python`, `.venv/bin/ruff`, `.venv/bin/black`, `.venv/bin/mypy`
  (the sandbox blocks `uv`'s cache). Target tests only; the coordinator runs the
  full suite.

## Workstream A — Change tags v1 (ADR 0026)

**Scope (M):** revision-scoped tag registry + applications.

- `ChangeTag` (name slug unique, display_name, description, active, defined_by/at)
  and `RevisionTag` (revision FK, tag FK, applied_by/name/at, unique pair) in
  `apps/core/models/`; one core migration.
- `apps/core/services/tags.py`: `resolve_tags`, `define_tag`, `set_tag_active`,
  `apply_tags`; domain errors `UnknownTag`/`InactiveTag`; idempotent seed of built-in
  tags via a data migration or management command.
- Thread optional `tags` through `create_revision` and page/move/restore services;
  write rows in the same transaction; include `tags` additively in the
  `revision.created` outbox payload; tags on delete/restore/protect/upload operation
  log details (no log-model change required).
- Permissions: `core.manage_change_tags` (sysop) and `core.apply_change_tags`
  (user/autoconfirmed); MediaWiki map `managechangetags`/`applychangetags`/`changetags`.
- REST: revision serializers expose `tags`; page create/edit accepts `tags`;
  `/api/v1/recent-changes/?tag=` filters; paginated prefetch to avoid N+1.
- MediaWiki: `action=edit/delete/undelete/protect/upload/move` accept `tags`;
  `prop=revisions` supports `rvprop=tags`; `list=recentchanges` emits tags and honours
  tag show/hide/filter; `action=maniptags` adds/removes tags on a revision.
- Web UI: tags field on edit/create/upload forms; tag chips in history/recent changes;
  `?tag=` filter on recent changes.
- Explicitly deferred: log-row interleaving, grouped recent changes, automatic tags,
  tag deletion-with-usage policy.
- Tests: service/permission/rollback, REST, MediaWiki, web UI, fresh-migrate seed.
- Docs: `docs/apps/core`, `api`, `webui`, `user`; `docs/contracts/events-v1.md`;
  ADR 0026.

## Workstream B — Block parity (ADR 0029)

**Scope (M):** one `apps/user` migration, page/action-aware evaluation.

- Refactor block evaluation in `apps/core/permissions.py` into an action+page aware
  helper preserving today's hard sitewide behaviour.
- Add `noemail` (default **True** for existing rows to preserve current behaviour),
  `allow_usertalk`, `hide_user` to `Block`; wire services, REST, web UI forms,
  MediaWiki `action=block` (`noemail`, `allowusertalk`, `hideuser`), and seeding for a
  new `user.hide_user` permission.
- Email: `send_email` is denied for `noemail` blocks only; other actions unchanged.
- Talk page exception: a blocked user may edit their own `User talk:` page when
  `allow_usertalk` is set; normalized username match; creation path included.
- Hide user: redact target username in block list/REST/MediaWiki/operation log for
  callers without `user.hide_user`; never hide from the target or privileged users.
- Block IDs: `unblock_block(id)` service + REST `POST /api/v1/blocks/{id}/lift`,
  web UI `#123` resolution, MediaWiki `action=unblock&id=`.
- Docs correction: soft edit-only IP blocks are already implemented; update
  `docs/todo.md`, ADR 0012, feature survey only if the coordinator has not.
- Deferred: full partial blocks (action/page namespace restriction model).
- Tests: each field, permission, redaction, ID lift, talk-page exception, email.
- Docs: `docs/apps/user`, `core`, `api`, `special`; ADR 0029.

## Workstream C — Scribunto parity and tracking categories (ADR 0027)

**Scope (M):** extend the Lua sandbox subset and surface errors as hidden
categories. `mw.html` is explicitly deferred: the renderer escapes all
non-generated markup, so a raw-HTML channel (render-v2 + Rust parity + sanitizer)
is a separate project; document that decision in ADR 0027.

- Per-render wall-clock **and** instruction budget: shared deadline in
  `_ExpansionBudget`, checked in every expansion loop and in the Lua debug hook;
  configurable via a setting; runaway modules render empty text.
- Add a documented `mw.language` subset (`getContentLanguage`, `new`/`getLanguage`,
  `isRTL`, `getDir`, `formatNum`, `plural`, `ucfirst`/`lcfirst`) driven by
  `settings.LANGUAGE_CODE`, with a pure-Lua prelude plus Python helpers.
- Add `mw.site.stats` (pages, articles, edits, files, users) via one cheap
  aggregate per page expansion, injected like `title_api`.
- Tracking categories: `expand_templates_with_tracking()` returns text plus
  tracking keys; template cycles, depth exhaustion, Lua errors and budget aborts
  add `Pages with template loops` / `Pages with script errors`. Store them in a
  server-managed `properties.tracking_categories` (stripped from client input),
  merge into the category projection through a registered projection, add
  `CategoryBinding.is_tracking` (property migration), hide them in page footers and
  MediaWiki category output for readers, and include them in rebuilds.
- Tests: Lua library behaviour, budget abort, stats, error/loop category injection,
  hidden rendering, idempotence, rebuild, API output.
- Docs: `docs/apps/template`, `docs/apps/parser`, `docs/apps/property`, ADR 0027.

## Workstream E — Hook and plugin system completion (ADR 0030)

**Scope (M):** make the typed hook host cover the features this program adds.

- Audit `common/hooks.py` and `apps/extension` against every `emit_operation` and
  service lifecycle event; list declared-but-never-fired and fired-but-untyped
  hooks.
- Add typed action/filter contracts (with args/return schemas) for at least:
  revision before/after create, page delete/restore, block/unblock, protection
  change, tag apply/remove, email send, rollback, and parser/render inputs.
- Extend `manage.py plugins [--hooks] [--check]` so a listener with the wrong
  signature, an unknown hook name, or a spec without a provider fails the check;
  keep plugin discovery/priority/error-policy behaviour.
- Wire the new contracts at the service boundaries after the feature branches merge
  (phase E2), with plugin tests proving ordering, veto/abort, and error isolation.
- Do not introduce runtime plugin installation or a sandbox; plugins remain trusted
  in-process code.
- Tests: registry, discovery, priorities, abort/error policy, check command,
  end-to-end plugin observing a block/tag/rollback.
- Docs: `docs/apps/extension`, `docs/common`, ADR 0030.

## Workstream F — Rollback (ADR 0031)

**Scope (M):** MediaWiki-style rollback, built on change tags.

- `rollback_page(page, performer, target_user, base_revid)` service: find the most
  recent contiguous revisions by `target_user`, restore the state before them as a
  new revision, require `core.rollback`, respect protection/blocks and `base_revid`.
- Apply the `rollback` change tag and emit an operation-log event and typed hook.
- REST `POST /api/v1/pages/{id}/rollback`, MediaWiki `action=rollback`
  (`title`/`pageid`, `user`, `summary`, `token` semantics matching the adapter), and
  a web UI rollback link in history/recent changes for permitted users.
- Permission `core.rollback` seeded to sysop, `MW_RIGHTS` mapping.
- Tests: success, conflict, permission, protection, tags, bot flag, API parity.
- Docs: `docs/apps/core`, `api`, `webui`, `user`; ADR 0031.

## Workstream CN — Chinese variant conversion (ADR 0033)

**Scope (M):** MediaWiki-style 字词转换.

- `zhconv` runtime dependency; `common/zh_variant.py` normalizes every Chinese
  i18n/MediaWiki code (`zh`, `zh-hans`, `zh-hant`, `zh-cn`, `zh-sg`, `zh-my`,
  `zh-tw`, `zh-hk`, `zh-mo`, `zh-hant-hk`, `zh-hant-mo`, `zh-hant-tw`, and unknown
  `zh-*` with a safe fallback) and converts text; non-Chinese configured languages
  are a no-op.
- Full `-{...}-` rule-flag support: variant selection, bare conversion, hidden `H`
  rules, `A` rule-application semantics, and safe handling of other/malformed flags;
  page-scoped rules with precedence and idempotence.
- `locale/zh_Hant` generated from the zh_Hans catalog (English msgids preserved,
  msgstr converted), Traditional/regional options in the footer and preferences,
  with the right script catalog activated.
- Render-time conversion of page text only: `-{...}-` variant markup (including
  `-{H|...}-` rules) before parse/render, and HTML text-node conversion after render
  (skipping tags, attributes, link targets, `pre`/`code`/`script`/`style`).
- Stored revisions, API source fields, search index and form textareas are never
  converted. Rust render-v1 is unchanged; conversion is an adapter-level post-render
  step documented in ADR 0033.

## Wave 3 candidates (only after the above are green)

- Hook emission wiring (phase E2) across revision/page/block/protection/tag/email/
  rollback/parse-render boundaries — ADR 0030 follow-up.
- Tag management (`Special:Tags`, REST tag administration, MediaWiki `list=tags`) —
  ADR 0034.
- Partial blocks (page/namespace/action restriction model) — ADR 0035.
- Watchlist change notifications (opt-in watcher email on revision create, deduped
  through the outbox) — ADR 0036.
- Recent-changes log-row interleaving and grouped rows — ADR 0037.

## Progress (2026-12-13)

- Merged: E (typed hooks, ADR 0030), D (bot passwords/protection log/notifications,
  ADR 0028), A (change tags, ADR 0026), C (Scribunto/tracking categories, ADR 0027),
  G (dedicated log pages, ADR 0032), K/K2/K3 (zh-Hans mirrors), F (rollback,
  ADR 0031), B (block parity, ADR 0029), E2 (hook emission wiring), T (tag
  administration, ADR 0034), W (watchlist notifications, ADR 0036), CN (Chinese
  variant conversion, ADR 0033), P (partial blocks, ADR 0035), RC (recent-changes
  log rows, ADR 0037), plus review fixes (Lua guard/formatNum/expansion cap,
  migration reverse, hook signature checks, N+1, tracking-category REST hiding,
  protection-log visibility, cache headers, tag-count visibility).
- Final verification: 1029 tests passed; ruff/black/mypy, Django checks, migration
  drift, fresh DB with expected group counts, all rebuild checks, interface-message
  extraction and Rust contract tests green.
- Remaining candidates (not scheduled): render-v2/`mw.html`, grouped recent changes,
  full action-API parity, Go read tier, core-language rewrite.

## Workstream D — Web UI completion (ADR 0028)

**Scope (M):** three related self-service / moderation pages.

1. `Special:BotPasswords` (`/special/bot-passwords/`, MediaWiki alias): create
   (name + expiry), show the secret exactly once on the POST response with
   `Cache-Control: no-store`, list, revoke; owner-scoped; creation requires
   `user.bot` but listing/revocation stays available without it; CSRF enforced;
   reuse the Preferences bot card via a shared partial.
2. `Special:Protection log` listing in the declarative catalogue:
   page/action/old→new/expiry/performer/reason/time, filters for page, action,
   level, expiry state and performer; visibility and deleted-page filtering.
3. Protection expiry notifications: new `ProtectionExpiryNotice` dedupe model in
   `apps/user` (one migration), `notify_protection_expiry` management command with a
   `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS` setting, recipients = protector + page
   watchers with confirmed, opted-in email; idempotent; report sent/skipped/failed.
- Tests: secret-once/no-store, CSRF, permission nuance, listing filters, mailoutbox,
  dedupe, opt-out, deleted rows.
- Docs: `docs/apps/webui`, `special`, `user`; ADR 0028.

## Integration order

1. Wave 1 in parallel worktrees: A, C, D.
2. Coordinator merges C → D → A, resolves shared-doc rows, runs full verification.
3. Wave 2: B against the merged tree (it needs D's migration and A's permissions).
4. Final: full pytest (PostgreSQL path documented), cargo tests, ruff/black/mypy,
   Django checks, migration drift, `rebuild_* --check`, `extract_interface_messages
   --check`, docs/zh mirrors, single push.
