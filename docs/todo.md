# Djanki TODO

Status as of 2026-12-13 (audited against the code and tests). The original P0/P1
defect list has been resolved or superseded by the core refactor. The current release
scope is complete; this document records completed work, deferred future goals and
the small follow-ups that remain unscheduled. Development guides are in
[development](development/index.md). The current-state MediaWiki gap list is
maintained in [the feature survey](arch/mw-feature-survey.md).

## Completed

- MediaWiki-namespace interface messages and the typed plugin host (2026-12-06):
  `apps.interface` projects `MediaWiki:<key>[/<language>]` pages into an
  override table, resolves `{% ui %}` through gettext plus a site/language
  fallback chain, injects `MediaWiki:Common.css`/`Common.js`, gated by
  `core.edit_interface`, with `Special:AllMessages`, rebuild/extract commands and
  search exclusion. `common/hooks.py` + `apps.extension` add typed action/filter
  contracts, priorities, error policy, plugin manifests, entry-point discovery
  and `manage.py plugins`, while the legacy hook API delegates to the same
  registry. See [ADR 0019](arch/decisions/0019-mediawiki-namespace-interface-messages.md)
  and [ADR 0020](arch/decisions/0020-typed-hooks-and-plugin-host.md).
- User and user-rights module (2026-12-06): typed `UserPreferences` with profile,
  language/timezone, email, recent-changes and watchlist defaults; `GroupGrant`
  history with expiry and `sync_user_rights`; `Special:UserRights`,
  `Special:GroupRights`, `Special:Block` and `Special:Unblock`; autoconfirmed
  promotion; password change/reset, email confirmation and user-to-user email;
  contributions/profile pages; revision patrol and autopatrol; recent-changes
  filters, byte deltas, diff/history/author links, watch emphasis and an RSS feed;
  REST plus `meta=userinfo`, `action=options/userrights/block/unblock/patrol` and
  `list=usercontribs/blocks` parity. See
  [ADR 0018](arch/decisions/0018-user-preferences-grants-and-patrol.md) and the
  [feature survey](arch/mw-feature-survey.md).
- Unified `Revision` + `Content` + `RevisionSlot`; one revision is a complete snapshot.
- Global numeric revid plus readable `p{page_id}-r{number}` slug.
- Page create/edit/move/delete/restore/protect/suppress services with transactions and
  `base_revid` conflict detection.
- Titles as properties with primary/aliases and release-preserving `TitleBinding`.
- Category bindings projected from `properties.categories` with release history and a
  rebuild command.
- Structured `PageProtection` + append-only `ProtectionLog`.
- Append-only `Block` history with expiry, block/unblock services and API.
- Autoblocks derived from a user's last-used IP; linked soft IP blocks reject writes
  while allowing reads and are lifted with their source user block.
- Core mutation services use a consistent `WriteResult[T]` success envelope.
- Per-model permissions, `post_migrate` group seeding, object-level `can()`/`require()`.
- DRF `/api/v1/`, OpenAPI, error envelope, anonymous-read policy.
- SQLite test matrix, PostgreSQL CI job, pre-commit, mypy/django-stubs, LICENSE.
- English architecture, app, API, route and development documentation.
- Projection registry (`apps/core.projections`): `core` no longer imports
  `apps.property`; projections register at startup (ADR 0011).
- Parser boundary: `WikitextParser` protocol + `parse_wikitext()` in core,
  `RegexWikitextParser` engine in `apps/parser` (ADR 0011).
- `gc_content` management command deletes unreferenced `Content` rows and reports
  reclaimed bytes.
- Category member/history selectors and `/api/v1/categories/{members,bindings}/`
  endpoints.
- Category page moves and swaps update member properties in revisions and preserve
  category binding release history atomically.
- Protection service split into `services/protection.py`; `edit_conflict()` unifies
  conflict payloads; shared `common/utils.actor_name` and `common/admin` read-only
  base classes.
- IP/range blocks (ADR 0012): `Block` targets users, IPs or CIDR ranges;
  `BlockedIpMiddleware` rejects anonymous traffic from blocked addresses; polymorphic
  `/api/v1/blocks/` endpoints.
- Revision comparison: `GET /api/v1/revisions/{lookup}/diff/` with unified text
  diffs and semantic property diffs; `GET /api/v1/namespaces/` exposes the registry.
- Paginated `/api/v1/recent-changes/` feed for newest visible page revisions.
- Revision API metadata includes parent, minor/bot flags, main-slot size and SHA-1;
  slot-level diffs and revision comparisons are available.
- The `/api.php` compatibility adapter supports thin `query`, `edit` and `move`
  translations to the core services.
- Revisions support additional named slot roles and content-model identifiers without
  changing the `Revision` model; unchanged extension slots carry forward on edits.
- Configurable namespace registry: built-in namespaces can be extended or overridden
  through `DJANKI_NAMESPACES`; title parsing, case rules and the namespaces API use
  the configured definitions.
- Test factories (`tests/factories.py`), query-count regression tests for the hot
  read paths, pytest-cov at 85% in CI.
- Production hardening: DRF throttling (anon 60/min, user 240/min) and
  `CSRF_TRUSTED_ORIGINS` from env in prod settings.
- Static/media settings, production JSON logging and proxy SSL header configuration.
- Initial `/wiki/{title}` rendering with read-permission checks and permanent
  alias/redirect canonicalization.
- Server-rendered main-slot editing at `/edit/{title}`, with service-level
  permissions, optimistic revision checks, and conflict draft preservation.
- Bounded template transclusion with positional/named parameters and cycle protection,
  integrated with parser target extraction and browser rendering.
- Template transclusion bindings and bounded cascading protection, synchronized on
  revisions and rebuildable with `rebuild_template_bindings`.
- Synchronous, named extension hooks and a unified operation log with target/time
  filters at `/api/v1/operations/`.
- English/Simplified/Traditional Chinese variant negotiation and a gettext catalog
  workflow, including render-time `-{...}-` conversion, regional Chinese options, and
  translated operation-history labels and API messages.
- Revision-synchronized current-page search with a rebuild/check command and
  paginated read-permission-aware query endpoint.
- Storage-backed file uploads and downloads with immutable file revision metadata,
  optimistic replacement conflicts, and file move events.
- Hashed, expiring/revocable bot passwords and OAuth2 bearer-token introspection
  with production HTTPS configuration and local permission enforcement.
- Title collation/limits: title character and UTF-8 byte limits are documented and
  tested separately, along with namespace case rules.
- First-release migration plan from the reset schema is documented in
  `docs/development/migrations.md`.
- Production `DJANGO_SECRET_KEY` storage and coordinated rotation guidance.
- Scope docs for the `webui`, `parser`, `search`, `special` and `extension` apps.
- Parser contract v1 (`docs/contracts/parse-v1.md`): engine-neutral JSON fixture
  (`apps/parser/contracts/parse-v1.json`), `apps.parser.conformance` adapter and
  tests proving a stub implementation passes while broken ones fail.
- Search contract v1 (`docs/contracts/search-v1.md`): index/query shapes and
  matching semantics fixed in `apps/search/contracts/search-v1.json`,
  `apps.search.conformance` suite, `DatabaseSearchBackend` reference adapter,
  and an independent in-memory implementation proving engine neutrality.
- Internal parse endpoint: `POST /internal/v1/parse` returns the parse-v1 shape,
  excluded from OpenAPI, gated by the shared `DJANKI_INTERNAL_TOKEN` and absent
  when the token is unset.
- Internal search endpoint: `GET /internal/v1/search` returns search-v1 hits,
  honours the caller's or anonymous read permission, rejects unknown actors and
  shares the same token gate and OpenAPI exclusion.
- Wikitext rendering v1 (`docs/contracts/render-v1.md`): headings, internal links,
  lists and emphasis render to escaped HTML with canonical cases, and `/wiki/`
  pages use the renderer instead of showing source markup.
- Transactional outbox (`docs/contracts/events-v1.md`): `revision.created`,
  `revision.deleted` and `revision.restored` are written in the write transaction;
  `relay_outbox` delivers them at least once, records failures for retry and marks
  delivered events.
- Browser navigation: revision history, revision permalinks, `?oldid=` links,
  recent changes, search and a home page (Main Page redirect or page index), with
  links from rendered pages and suppressed-revision filtering.
- Search ranking: title matches rank before text/property matches, with newest-first
  ordering inside each tier; the search-v1 contract still leaves order unspecified.
- MediaWiki `action=query&prop=revisions`: `rvlimit`/`rvprop` select revision fields
  (ids, timestamp, user, comment, size, flags, content), newest first, with suppressed
  revisions hidden from readers and unknown props rejected.
- MediaWiki `action=query&list=allpages|search`: alphabetical active titles with
  `aplimit`, and search-service hits with `srsearch`/`srlimit`; unknown list modules
  and missing search terms are explicit validation errors.
- MediaWiki `action=parse`: renders the current revision through the parser and
  renderer boundaries, returning MediaWiki's `text.*` shape under read permission.
- MediaWiki `prop=categories|links`: category rows from the properties slot and
  deduplicated link rows from parser facts, with namespace prefixes resolved.
- Parser facts extended additively with `sections` (heading texts) and `categories`
  (category-link targets), covered by new parse-v1 conformance cases and exposed by
  `/internal/v1/parse`.
- MediaWiki `list=recentchanges`: newest-first edit rows with revision, page, user,
  timestamp, comment and flag fields, honouring visibility and `rclimit`.
- MediaWiki `list=prefixsearch`: normalized title-prefix matching over active primary
  bindings with namespace, title and page id results.
- Renderer nested lists and `[https://…]` external links (http/https only,
  `rel=nofollow`, escaped labels), with new render-v1 conformance cases.
- MediaWiki `list=logevents`: operation-log entries mapped to log type/action with
  `letype`/`lelimit`, hiding delete logs from callers without the delete review right.
- MediaWiki continuation for `allpages`, `prefixsearch`, `search`, `recentchanges`
  and `logevents`, with module tokens and the generic `continue` marker.
- MediaWiki `action=delete`/`undelete`: POST-only soft delete and restore through
  the core lifecycle services, with undelation resolved via title-binding history.
- MediaWiki `action=protect`: MediaWiki protection pairs and expiry parsed into the
  structured protection service, with explicit validation errors.
- MediaWiki `action=upload`: POST-only multipart uploads through the file service,
  with `filename`/`comment` and explicit missing-file rejection.
- Parser `images` facts and MediaWiki `prop=images`: unique file links normalized to
  File-namespace titles, with additive parse-v1 conformance coverage.
- Renderer tables: `{| ... |}` rows, header/data cells, captions and inline markup,
  with new render-v1 conformance cases.
- MediaWiki `list=allimages`: active file records with download URLs, `ailimit`,
  `aifrom` and title-key continuation.
- Renderer link semantics: category links are hidden, category-only paragraphs
  omitted, and file/image links become File-page links with new conformance cases.
- MediaWiki `prop=imageinfo`: File-namespace metadata (URL, size, sha1, mime,
  timestamp, user) with a `missing` marker for absent files.
- Web UI file description pages: `/wiki/File:{name}` renders stored metadata and a
  download link, making rendered file links reachable.
- Web UI revision diffs: `?diff=prev&oldid=` and `?diff=N&oldid=M` render unified
  main-slot diffs with page, suppression and parent checks.
- Renderer definition lists: `;`/`:` lines become `dl`/`dt`/`dd`, including the
  same-line `; term : definition` form.
- MediaWiki `prop=info&inprop=url|protection`: page/edit URLs and active
  protection rows with explicit validation for unknown inprops.
- Rust parse-v1 service (`services/parser`): passes the checked-in
  conformance fixture under `cargo test`, serves `/internal/v1/parse`, and Django
  switches to it via `DJANKI_PARSER_SERVICE_URL` with contract-version checks.
- File-usage projection: `FileUsageBinding` tracks parsed file links per current
  revision with release history, delete/restore handling, `rebuild_file_usage`, and
  MediaWiki `prop=fileusage`.
- Rust render-v1: the service serves `/internal/v1/render` and passes the checked-in
  render-v1 fixture; the Django remote adapter renders through it.
- Rust markdown-v1: the service serves `/internal/v1/render-markdown`, passes the
  markdown-v1 fixture, and the remote adapter uses it when configured.
- Rust search-v1: `services/search` passes the checked-in fixture, serves the internal
  query/index routes, is fed by the outbox sink, persists through an append-only log
  and supports `push_search_index`.
- Renderer image maps: linked uploaded files render as `<img>` in the web UI through
  a caller-supplied filename-to-URL map, in both Python and Rust renderers.
- Table classes: `class="..."` on table and cell lines is preserved (escaped) in
  both renderers, with new render-v1 cases.
- Watchlist: `user.Watch`, watch services, REST and MediaWiki endpoints, a web UI
  toggle and `/watchlist/`.
- Template parser functions and magic words: `#if`, `#ifeq`, `#switch`, `#expr`,
  `#ifexist`, page/site magic words, with page context wiring.
- Renderer nested tables and `class`/`id` table attributes, with conformance cases.
- Browser page creation from a missing title (Markdown default), category member
  pages, paginated web search and a file upload form.
- Browser content and property editing (2026-12-07): `/edit/{title}` edits only the
  main slot, while `/properties/{title}` edits aliases, categories and infobox
  key/value rows with one row per value and explicit remove controls, so property-only
  changes are ordinary revisions; every page view lists its categories, Category pages
  separate subcategories from member pages, `/move/{title}` renames pages and revises
  category members, and `GET /api/v1/categories/` lists used categories with counts.
  See [ADR 0022](arch/decisions/0022-browser-content-and-property-editing.md).
- Native Markdown content language (ADR 0015): `markdown` is the default content
  model, `markdown-v1` contract and CJK-safe emphasis, web UI/action=parse dispatch
  by content model, and MediaWiki edit restricted to wikitext pages.
- MediaWiki `meta=siteinfo|userinfo`, `list=allusers|allcategories`, and image
  thumbnails (`thumb`, `NNpx`, caption) in both renderers.
- Contract conformance is an explicit CI step (`parser`, `search`, `outbox` suites),
  and `docs/common/index.md` now documents the real `common/` helpers and the
  intentional `infrastructure/` placeholder.
- Template modules and category sort keys (2026-12-09): include directives
  (`<noinclude>`/`<includeonly>`/`<onlyinclude>`), nested parameter defaults,
  `#ifexpr`/`#iferror`/`#titleparts`/`#time`, the built-in `Module:` namespace, a
  sandboxed Lua `#invoke` runtime (optional `lupa` extra), module dependency bindings
  for cascading protection, category sort keys/default sort keys, and hidden
  categories (`__HIDDENCAT__`). See
  [ADR 0025](arch/decisions/0025-template-modules-and-category-sort-keys.md).
- Revision change tags (2026-12-13): `ChangeTag` registry and `RevisionTag`
  applications with a built-in tag seed, transactional application on create/edit/
  move/restore/protect/upload, `core.manage_change_tags` and
  `core.apply_change_tags`, REST and MediaWiki `tags`/`rvprop=tags`/`action=maniptags`,
  recent-changes tag filtering, tag chips and filters in the web UI, and the additive
  `tags` field in `revision.created`. See
  [ADR 0026](arch/decisions/0026-change-tags.md).
- Scribunto and tracking categories (2026-12-13): a per-render wall-clock budget
  (`DJANKI_TEMPLATE_CPU_SECONDS`), `mw.language`, `mw.site.stats`, and hidden
  `Pages with script errors` / `Pages with template loops` tracking categories
  recomputed on main-slot writes and projected with `CategoryBinding.is_tracking`.
  `mw.html` remains deferred pending a sanitized raw-HTML channel. See
  [ADR 0027](arch/decisions/0027-scribunto-libraries-and-tracking-categories.md).
- Bot passwords, protection log and expiry notices (2026-12-13):
  `Special:BotPasswords` create/list/revoke with a one-time secret,
  `Special:Protection log` with page/action/level/expiry/performer filters, and the
  idempotent `notify_protection_expiry` command with
  `DJANKI_PROTECTION_EXPIRY_WARNING_DAYS`. See
  [ADR 0028](arch/decisions/0028-bot-passwords-protection-log-and-notifications.md).
- Typed hook completion (2026-12-13): hooks v1.1 contracts for revision, page,
  block, protection, tag, email, rollback, parser and render boundaries; argument/
  return validation; `manage.py plugins --check` diagnostics for unknown specs,
  bad signatures, kind mismatches, duplicate replacements and missing providers; and
  `apps/core/services/hooks_helpers.py`. Emission wiring covers revisions, page
  delete/restore, protection, tags, email, blocks and rollback; parser/render
  filters remain. See
  [ADR 0030](arch/decisions/0030-typed-hook-completion.md).
- Dedicated operation-log pages (2026-12-13): `/special/log/<type>/` for delete,
  block, rights, upload, move and patrol, with target/performer/day filters, a shared
  tab strip, event-cell links from the unified log, and visibility rules that hide
  deleted/suppressed targets and IP block rows from callers without the matching
  rights. See [ADR 0032](arch/decisions/0032-dedicated-log-pages.md).
- Rollback (2026-12-13): `core.rollback` and `rollback_page()` revert a target user's
  newest contiguous edits to the preceding revision, apply the `rollback` tag, log
  `page.rolled_back` and emit `rollback.perform`; exposed through REST, MediaWiki
  `action=rollback` and history/recent-changes buttons. See
  [ADR 0031](arch/decisions/0031-rollback.md).
- Block parity (2026-12-13): `noemail`, `allow_usertalk`, `hide_user` with
  redaction across REST/MediaWiki/special listings/operation logs, numeric block-ID
  lookup and lift, an action/page-aware block evaluator, and typed block hooks. See
  [ADR 0029](arch/decisions/0029-block-parity.md).
- Tag administration (2026-12-13): `Special:Tags` list/define/activate/deactivate,
  REST `/api/v1/tags/` and `/api/v1/tags/{name}/revisions/`, and MediaWiki
  `list=tags` with `tgprop`/`tgtag`/continuation. See
  [ADR 0034](arch/decisions/0034-tag-administration.md).
- Partial blocks (2026-12-13): `BlockRestriction` action/page/namespace rows,
  sitewide-overrides-partial evaluation, REST/MediaWiki/web UI surfaces and block
  listing badges. IP partial restrictions are method-level for anonymous requests;
  see [ADR 0035](arch/decisions/0035-partial-blocks.md).
- Recent-changes log rows (2026-12-13): delete/block/rights/upload/move/patrol
  operation rows are interleaved with revisions in the web page and MediaWiki
  `list=recentchanges`, with shared visibility rules and `hidelog`/`logtype`/
  `rctype` filters. See [ADR 0037](arch/decisions/0037-recent-changes-log-rows.md).
- Watchlist change notifications (2026-12-13): the opt-in `notify_watchlist`
  command emails confirmed, opted-in watchers for `revision.created` events with a
  `WatchlistNotice` dedupe table, excluding the author and hidden content. See
  [ADR 0036](arch/decisions/0036-watchlist-notifications.md).
- MediaWiki bundled-extension parity (2026-12-13): the browser moderation surface
  (delete/undelete/protect/revision suppression), Cite footnotes and
  SyntaxHighlight in render-v1 with Rust parity, ConfirmEdit-style CAPTCHA,
  config-driven title/username/spam blacklists, account renaming, Nuke mass
  deletion, XML import/export, TemplateData, PageImages and CiteThisPage, an
  interwiki prefix map with rendering and administration, file version history
  and upload-new-version/delete/protect/move, raw watchlist editing and expiry,
  grouped and live-polling recent changes, editor syntax overlay/find-replace and
  a media lightbox, search namespace filters/highlighting/suggestions/opensearch,
  Action API `formatversion`/MediaWiki error envelope/`assert`/`maxlag`, and
  interwiki-aware rendering. See ADRs 0038–0054.
- Second MediaWiki-parity program (2026-12-14): the `Djanki:` interface
  namespace (with `MediaWiki:` aliases), deeper renderer support (nowiki/pre,
  heading ids/TOC, red links, table attributes, image options, galleries),
  ReplaceText, listing and tool special pages (including MergeHistory,
  ComparePages, ExpandTemplates, Purge and ApiHelp), Action API completion
  (selectors, generators, tokens, continuation, XML, compare/expand/purge/
  emailuser), a persistent job queue, per-action rate limits, AbuseFilter,
  CheckUser, TOTP 2FA, Echo notifications and Thanks, XML import/export
  filters/bookmarks for recent changes, raw watchlist/expiry, watchlist feeds,
  media metadata/thumbnails/playback, watcher counts and history byte sizes,
  friendlier permission errors and subsequent-IP autoblocks, RTL layout,
  TemplateData-aware insertion, CodeEditor content models, Gadgets and an
  editable sidebar. See ADRs 0055–0076.

## Future goals (deferred)

The current release scope is complete. These are future goals, deferred or gated on
measurement; they are not commitments to the current release:

- **Remaining Scribunto libraries** (`mw.html`) and render-v2. A sanitized
  raw-HTML channel is still required for `mw.html` and full parser parity;
  `mw.language`, `mw.site.stats`, the CPU budget, Cite, SyntaxHighlight, nowiki/pre,
  heading ids/TOC, red links, table attributes, image options and galleries are
  implemented. Math, section transclusion and some MediaWiki parser edge cases
  remain.
- **Full MediaWiki action-API parity** beyond the documented subset. Selectors,
  generators, `meta=tokens`, continuation, XML and the compare/expand/purge/
  emailuser actions are implemented; the login family, `revisiondelete`, feeds,
  PHP/YAML formats and several query props/lists remain.
- **Skincare and editor depth**: alternate skins (Vector/MonoBook/Timeless/
  MinervaNeue), a full visual editor (VisualEditor/Parsoid), and the remaining
  CodeMirror/WikiEditor features.
- **Platform depth**: parser/page/object caches, interwiki-aware infrastructure
  beyond the local map, CentralAuth/global accounts, Wikidata/Translate, Echo's
  cross-wiki delivery, file transcoding/TimedText, and AbuseFilter/CheckUser
  operational hardening.
- **Go read/gateway tier.** A future goal to evaluate when profiling shows origin
  read QPS or framework CPU justifies it (ADR 0014).
- **Core implementation-language rewrite.** A long-term future goal, not scheduled.

## Not current goals

- **Global/central special pages** (global accounts, blocks and groups, OAuth
  registration, 2FA, gadgets, TimedText, Lint, cross-wiki data). These need
  subsystems Djanki does not have and are not a goal for now.

## Tracked follow-ups

Small, unscheduled follow-ups. They are documented in the app docs/ADRs and do not
block the feature-complete status above:

- Full oversight-style removal of hidden usernames from revision history remains
  deferred.
- Run `manage.py sync_user_rights` from cron if expiring group grants must stop
  granting exactly at their expiry rather than at the next login/rights change.
- Change tags, grouped/live recent changes, saved filter bookmarks and
  highlighting rules are implemented (ADR 0026/0049/0067).
- Search suggestions now scan a configurable 2,000-title prefix/recent window
  (`DJANKI_SEARCH_SUGGEST_SCAN_LIMIT`, ADR 0073); larger recall needs a measured
  index scan.
- Parser/page/object caches and alternate skins remain unscheduled (see Future
  goals).

## Historical note

The pre-refactor audit identified circular non-null page foreign keys, three title
sources of truth, a broken title-sync signal, split revision IDs, permission seeding
before `Permission` creation, non-atomic writes, and broken category timestamps. Those
issues were resolved by the model reset and the services described in the ADRs.
