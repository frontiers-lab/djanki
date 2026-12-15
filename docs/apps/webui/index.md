# Web UI App

The browser routes include `/` (redirecting to the main page), `/wiki/{title}` for
reading and editing/history/watch/moderation actions under separate top-level prefixes (`/edit/{title}`,
`/move/{title}`, `/history/{title}`, `/watch/{title}`, `/delete/{title}`,
`/protect/{title}`) so a page title may itself be
`edit/sth` or `sth/edit` without colliding. For MediaWiki compatibility, `/wiki/{title}`
also accepts `?action=edit`, `?action=history` and `?action=watch`; both styles resolve
the same title and never conflict with a title containing `/edit`,
`/r/{revid-or-slug}`
for revision permalinks, `/recent-changes/` and `/search/`. Read routes resolve titles
through `apps.core.services.titles.resolve_title`, permanently redirect aliases and
redirect pages to the canonical title, and render the main slot through
`render_markdown_text()` for Markdown pages or `render_wikitext()` for wikitext
pages: headings, internal links, lists and emphasis are HTML, and all
other source text is escaped. CSS, JavaScript and JSON main slots render through
`render_code_text()` as escaped `<pre><code>` with a visible model label; they are
never executed, expanded or parsed as wikitext (ADR 0074).

The content editor calls `edit_page()` with the displayed
revision ID, or `create_page()` with `base_revid=0` for a missing title, and preserves
drafts on edit conflicts. It reuses the same textarea and syntax overlay for code
models: the model badge and `data-editor-language` follow the page model, Markdown
formatting tools are hidden, and JSON is validated by the service before any
revision is written, with an invalid document re-rendered in place so formatting is
not lost. `/new/` and a missing-page `/edit/{title}` show a content-model selector.
`css`, `js` and `json` appear only for callers with `core.edit_content_model`;
`/new/` carries the choice to `/edit/{title}?model=...`. An existing page's model is
shown as a badge and cannot be changed. Properties have their own editor at `/properties/{title}`:
aliases, categories (with an optional per-row sort key and a page-level default sort
key) and infobox entries are one-per-row add/remove controls, and File
pages also edit their license/description/author/source there. Category pages whose
main slot contains `__HIDDENCAT__` are omitted from member page footers and show a
hidden-category notice. Both editors save
through `edit_page()`, so a property-only change is still an ordinary revision
(ADR 0022). Moving a page from the browser calls `move_page()` and can leave a
redirect. Template transclusion and sandboxed `{{#invoke}}` modules are applied before
rendering; Module-namespace pages are edited as ordinary wikitext pages and displayed as
escaped Lua source without transclusion. Linked uploaded files
render through an image map, including `thumb` figures, `NNpx` widths and captions;
broader navigation and non-numeric image sizing remain.

Chinese readers can select a script or regional variant in the footer or
Preferences. `apps.webui.middleware.ChineseVariantMiddleware` keeps the regional
code (`zh-tw`) for content conversion and activates the shared
`locale/zh_Hans`/`locale/zh_Hant` catalogue. Read paths apply
`common.zh_variant.convert_markup()` to expanded source before rendering (so
`-{...}-` rules work) and `convert_html()` to rendered text nodes after the
`render.html` filter. Link targets, attributes, stored revisions, edit
textareas and API source fields are never converted; the editor preview and the
browser diff are display surfaces and are converted. See
[ADR 0033](../../arch/decisions/0033-chinese-variant-conversion.md).

## Frontend coherence (ADR 0077)

The shell renders every surface on one raised sheet; the self-hosted
Literata/Schibsted Grotesk variable fonts are declared with `@font-face` in
`djanki.css`. The header search box offers title suggestions from
`/api/v1/search/opensearch/` as progressive enhancement (the form works
without JavaScript). Native Markdown rendering receives the same
`existing_titles`/`interwiki_map` as wikitext, so red links and interwiki
links behave identically in both content models, and Markdown pipe tables
render as tables. Search excerpts strip source markup at display time.
Operators must run `compilemessages` for the Chinese chrome; missing entries
fall back to English per key.

## Text direction

The shell supports right-to-left layout. `common/text_direction.py` resolves the
`dir` attribute for every full document: an explicit `?text_direction=ltr|rtl`
preview parameter wins for that response, then the signed-in preference copied to
the session as `_text_direction`, then the active interface language (the same
value rendered on `<html lang>`). `apps.webui.context_processors.page_meta` exposes the
result as `text_direction`, and `base.html` renders
`<html lang="…" dir="…">`. See
[ADR 0072](../../arch/decisions/0072-rtl-layout.md).

`UserPreferences.text_direction` accepts an empty value (follow the language),
`ltr` or `rtl`; the profile section of `/preferences/` renders the control, and
the value is validated by `apps.user.services.preferences`. Like language and
timezone it is copied into the session at sign-in and on save, so rendering does
not query the preference row.

No RTL language is advertised in `settings.LANGUAGES`: the shipped Chinese
catalogues read left-to-right and there is no translated RTL catalogue. The
preview parameter exists so the mirrored layout can be reviewed without claiming
an untranslated language. When a translated RTL catalogue lands, adding its code
to `LANGUAGES` is sufficient; the resolver already recognises `ar`, `he`, `fa`,
`ur` and the other RTL subtags. The direction helpers are shared with
`mw.language.isRTL`/`getDir` in the Lua runtime.

## Anti-abuse challenge (CAPTCHA)

`DJANKI_CAPTCHA` selects the ConfirmEdit-equivalent gate. It defaults to `off`;
the `simple` value enables a small arithmetic question (for example, "What is
3 + 4?") whose challenge is stored server-side in the request session
(ADR 0040). In simple mode the question appears on:

- `/register/` account creation;
- `/password-reset/` as a light anti-abuse gate;
- anonymous page creation and anonymous edits on `/new/` and `/edit/{title}`.

Signed-in edits are exempt. A correct answer is required, is compared with
`secrets.compare_digest`, expires ten minutes after it is issued and is consumed
once. A wrong, missing or expired answer re-renders the form with the posted
draft intact and a fresh question. The gate adds no model, migration or external
dependency, and every route behaves exactly as before when the setting is `off`.

## Friendly error pages

Browser action routes share `apps.webui.errors` and
`webui/templates/webui/error.html` for expected refusals. A reader sees the
action, the target title, a one-sentence explanation and the next step instead
of a bare status line. `apps.core.permissions.denial()` mirrors `can()` and
returns a structured `AccessDenial` reason without changing the API path:

- `anonymous` — with a sign-in link carrying the current path as `next`;
- `inactive` — a soft-deleted or disabled account;
- `blocked` — with the active block's stored reason, issuer and expiry, plus a
  link to the caller's own talk page to request an unblock;
- `permission` — the account lacks the global right;
- `interface` — MediaWiki-namespace editing without `core.edit_interface`;
- `deleted` — the page is soft-deleted and the action cannot touch it;
- `protection` — a direct `PageProtection` row is stronger than the caller;
- `cascading` — protection inherited through a transcluded template.

The shared page reports the required protection level, links back to the page,
and offers sign-in, create and search actions when they apply. Permission,
block and protection failures return `403`; a missing target on a browser
action route returns `404` with create and search links. Covered routes include
`/edit/{title}` (existing and missing titles), `/new/`, `/properties/{title}`,
`/templatedata/{title}`, `/move/{title}`, `/delete/{title}`,
`/undelete/{title}`, `/protect/{title}`, `/upload/` and `/watch/{title}`.
Read-path privacy is unchanged: suppressed and deleted pages still resolve to
the ordinary `404`/missing-page behaviour before the shared page is considered.

JSON surfaces keep their envelopes. `apps.api.errors` and the MediaWiki adapter
are untouched, and `BlockedIpMiddleware` returns the same
`{"error": {"code": "ip_blocked", ...}}` body for `/api/`, `/internal/` and
`application/json` callers. For a browser route it renders the same shared
template with the matching block's reason and expiry; an authenticated caller
who is also the source of a derived autoblock sees the user-block explanation
rather than the generic IP error.

## Routes

| Route | View | Purpose |
| --- | --- | --- |
| `/` | `navigation.home_view` | Redirects to the main page named by `Djanki:Mainpage` (or legacy `MediaWiki:Mainpage`; default `Main Page`) |
| `/login/` | `accounts.login_view` | Sign-in form with "Keep me signed in"; starts a tracked session and honours a safe `next`. An account with a confirmed TOTP factor first gets a CSRF-protected code form, and no session row exists until the code passes |
| `/logout/` | `accounts.logout_view` | POST-only sign-out; revokes the current session row |
| `/register/` | `accounts.register_view` | Self-service account creation, gated by `SiteConfig.open_registration` and `no-create` blocks |
| `/preferences/` | `users.preferences_view` | Profile, recent-changes, watchlist, notifications, gadgets, email, password, security, sessions and tokens sections |
| `/password-reset/` | `users.password_reset_request_view` | Request a reset link (always reports success) |
| `/password-reset/{uidb64}/{token}/` | `users.password_reset_confirm_view` | Set a new password from a reset link |
| `/confirm-email/{token}` | `users.confirm_email_view` | Confirm a pending email address |
| `/contributions/{username}` | `users.contributions_view` | Profile and paginated revisions; also accepts an IP, with namespace, tag, minor, top-edit, month/date-range and reviewer-only deleted-contribution filters |
| `/user/{name}/email` | `users.email_user_view` | Wiki-mediated email (`user.send_email`) |
| `/user/{name}` / `/user/{name}/talk` | `users.user_page_view` / `user_talk_view` | Redirect to the `User:`/`User talk:` page |
| `/special/user-rights/` | `special_users.user_rights_view` | Load an account and change groups |
| `/special/rename-user/` | `special_users.rename_user_view` | Rename an account (`user.change_user_rights`), optionally moving its `User:`/`User talk:` pages and showing moved/skipped pages (ADR 0042) |
| `/special/group-rights/` | `special_users.group_rights_view` | Group × permission matrix |
| `/special/block/` / `/special/unblock/` | `special_users.block_view` / `unblock_view` | Place or lift a block; options include no-email, own-talk, hide-user and partial action/page/namespace restrictions, and unblock accepts `#123` |
| `/special/tags/` | `tags.tags_view` | List the change-tag registry with usage, define/update tags, and activate/deactivate without deleting history; `/wiki/Special:Tags` redirects here |
| `/special/abuse-filter/` | `abuse.abuse_filter_view` | List, create, edit, enable and disable abuse-filter definitions; `core.edit_interface` required for the page and every action, and rule/action/tag references are validated (ADR 0062) |
| `/special/abuse-filter/log/` | `abuse.abuse_filter_log_view` | Append-only matched-filter history; hidden rows require `core.suppress_page` or superuser (ADR 0062) |
| `/special/interwiki/` | `special.special_interwiki_view` | List the interwiki prefix map; `core.edit_interface` holders add, update and delete prefixes; `/wiki/Special:Interwiki` redirects here (ADR 0048) |
| `/special/gadgets/` | `interface.gadgets_view` | List and validate `Djanki:Gadget-` JSON definitions for `core.edit_interface` holders; `/wiki/Special:Gadgets` redirects here (ADR 0075) |
| `/special/bot-passwords/` | `users.bot_passwords_view` | Owner-scoped bot-password list/create/revoke; the generated secret is shown once with `no-store`; `/wiki/Special:BotPasswords` redirects here |
| `/special/log/{type}/` | `special.special_log_view` | One dedicated MediaWiki log (`delete`, `block`, `rights`, `upload`, `move`, `patrol`); unknown types 404 |
| `/special/nuke/` | `special.special_nuke_view` | Preview and mass-delete pages by case-insensitive title prefix; `core.delete_page` required (ADR 0043) |
| `/special/cite-this-page/` | `special.special_cite_this_page_view` | Citation snippets (plain text, wiki markup, permalink) for a page or oldid; read right required (ADR 0053) |
| `/special/export/` | `special.special_export_view` | GET form (titles, prefix, namespace, all-revisions) that streams a MediaWiki XML export of readable pages (ADR 0054) |
| `/special/import/` | `special.special_import_view` | Upload a restricted MediaWiki XML file, choose conflict policy and dry-run, and review per-page outcomes; `core.import_data` required (ADR 0054) |
| `/special/replace-text/` | `special.special_replace_text_view` | Preview and apply literal or regex replacements across current page text, with namespace/category filters, dry run and per-page results; `core.edit_page` required (ADR 0066) |
| `/special/merge-history/` | `special.special_merge_history_view` | Merge a source page's older revisions into a destination history; `core.delete_page` plus destination edit required (ADR 0058) |
| `/special/compare-pages/` | `special.special_compare_pages_view` | Side-by-side main-slot diff of two pages or revisions (ADR 0058) |
| `/special/expand-templates/` | `special.special_expand_templates_view` | POST-only template expansion preview; nothing is saved (ADR 0058) |
| `/special/purge/` | `special.special_purge_view` | Re-render a page and report the render-cache state; no persistent cache exists yet (ADR 0058) |
| `/special/api-help/` | `special.special_api_help_view` | Readable list of the implemented `/api.php` modules plus the `/api/docs/` link (ADR 0058) |
| `/special/checkuser/` | `checkuser.special_checkuser_view` | Superuser-only CheckUser lookups by account, IP or user agent with bounded event and aggregate tables and a retention note; every lookup writes `checkuser.lookup` (ADR 0063) |
| `/wiki/{title}` | `pages.page_view` | Read a page, canonicalize titles, `?oldid=` permalink, `?diff=` unified diff, and show its categories; a Category page separates subcategories and member pages |
| `/wiki/File:{name}` | `pages.page_view` (file branch) | File facts, bounded version history with per-version downloads, license/description metadata, rendered body, categories and download link; moderators can inspect a deleted file and restore it |
| `/history/{title}` | `navigation.history_view` | Paginated revision history with permalinks, change-tag chips, and each row's main-slot size and signed parent delta |
| `/edit/{title}` | `pages.edit_view` | Edit only the main slot with a summary, minor flag and comma-separated change tags; creates a missing page with a chosen content model (`markdown` default, `?model=` preselects), including `css`/`js`/`json` for `core.edit_content_model` holders |
| `/properties/{title}` | `pages.properties_view` | Edit aliases, categories and infobox key/value rows; File pages also edit license, description, author and source |
| `/move/{title}` | `pages.move_view` | Rename/swap a page, with an optional redirect; a File title calls `move_file()` so the file and description page move together |
| `/delete/{title}` | `pages.delete_view` | CSRF-protected delete form with reason and hidden `base_revid`; a File title calls `delete_file()` to remove the file and description page together |
| `/undelete/{title}` | `pages.undelete_view` | CSRF-protected restore form; a File title calls `restore_file()`, otherwise `restore_page()` |
| `/protect/{title}` | `pages.protect_view` | Edit/move/create levels (`open`/`autoconfirmed`/`sysop`), shared expiry and reason; calls `protect_page()` |
| `/suppress/{revision_id}` | `navigation.suppress_revision_view` | POST: set or clear revision suppression via `suppress_revision()`, using the page's current revision as `base_revid` |
| `/special/deleted-pages/` | `special.special_listing_view` | Deleted-page listing requiring `core.delete_page`, with each title's release history and a restore link |
| `/paragraphs/{title}` | `paragraphs.paragraphs_view` | Paragraph list, lock state and pending merge proposals |
| `/paragraphs/{title}/lock` | `paragraphs.paragraph_lock_view` | Claim or release a paragraph lock |
| `/paragraphs/{title}/edit` | `paragraphs.paragraph_edit_view` | Submit a paragraph modification or deletion |
| `/paragraphs/{title}/proposals/{id}/…` | `paragraphs.proposal_*` | Decide, apply or withdraw a merge proposal |
| `/r/{revid-or-slug}` | `navigation.revision_view` | Render one revision with metadata |
| `/recent-changes/` | `navigation.recent_changes_view` | Newest visible revisions and operation-log rows with MediaWiki-style filters, byte deltas, log-type chips and patrol state; `group=page` paginates over page groups and `live=1` arms client polling. A signed-in POST saves or deletes a named filter bookmark |
| `/recent-changes/updates/` | `navigation.recent_changes_updates_view` | JSON `{"rows", "latest"}` of rows newer than `since`, using the page's filters and visibility rules (max 100 rows) |
| `/recent-changes/feed/` | `feeds.RecentChangesFeed` | RSS feed of the newest merged revision and log rows; `?format=atom` serves the same items as Atom |
| `/recent-changes/feed/atom/` | `feeds.RecentChangesAtomFeed` | Atom 1.0 feed of the newest merged revision and log rows |
| `/patrol/{revision_id}` | `navigation.patrol_revision_view` | POST: mark a revision patrolled |
| `/rollback/{title}` | `navigation.rollback_view` | POST: revert one editor's newest consecutive edits (ADR 0031) |
| `/search/` | `navigation.search_view` | Search form and paginated current-revision results, with an optional namespace filter, highlighted terms and did-you-mean links when a query matches few pages |
| `/watchlist/` | `navigation.watchlist_view` | Recent changes to the signed-in user's watched pages; `since=last` shows only changes newer than the watermark, `POST action=seen` advances it, `POST action=clear` empties the list, and permitted readers get per-row patrol/rollback controls |
| `/watchlist/feed/{token}/` | `feeds.WatchlistFeed` | RSS feed of the token owner's watched-page changes; the token is a revocable bearer secret |
| `/watchlist/raw/` | `navigation.watchlist_raw_view` | GET/POST bulk editor: one `Namespace:Title` per line, add or remove mode, per-line results with normalized invalid lines; `action=watch_linked` watches every existing page linked from a source page |
| `/watchlist/pages/` | `navigation.watchlist_pages_view` | Watched pages with expiry state and per-row set/renew/clear forms |
| `/upload/` | `pages.upload_view` | Upload a file with optional license, description, author, source, categories and change tags; `?title=File:{name}` opens a new-version form that submits the displayed revision as `base_revision` |
| `/wiki/Category:{name}` | `navigation.category_view` | Category description and visible member pages |
| `/watch/{title}` | `pages.watch_view` | POST: add/remove the page from the watchlist; optional `days` or ISO `expiry` sets when it stops counting |

Suppressed revisions are hidden from readers without `core.suppress_page`; deleted and
suppressed pages follow the same read-permission rules as the REST API.

History rows annotate each revision with its stored main-slot size and the signed
difference from the parent revision; a first revision (no parent) is labelled `new`.
Revision permalinks show the same pair. Both read `Content.size` through
`apps.core.selectors.annotate_byte_change`, so a listing stays at one query.

`/contributions/{username}` accepts `namespace`, `tag`, `hideminor`, `top`
(current revision of each page), `month`/`year` and `start`/`end`, and applies
the shared `apps.user.services.contributions` rules. `deleted=1` lists deleted
contributions only and appears in the form only for callers holding the
deleted-content review right; everyone else sees no deleted rows. A deleted
page's row falls back to the newest released title binding, resolved once per
page. `/special/page-info/` shows the page's unexpired watcher count (count only,
read-gated). See [ADR 0070](../../arch/decisions/0070-watcher-counts-history-sizes-and-contribution-filters.md).

The watchlist surfaces share `apps.user.services.watchlist`: the page toggle and the
watched-pages forms pass a `days` count or an ISO `expiry` through
`apps.webui.watch_expiry` (date-only values expire at the end of that day in the
active timezone; blank or `infinite` means permanent). Expired watches disappear
from `/watchlist/` and `/watchlist/pages/`, and `/watchlist/raw/` reports
`added`/`removed`/`unchanged`/`invalid` per line while committing the valid lines
in one transaction. See [ADR 0046](../../arch/decisions/0046-watchlist-raw-edit-and-expiry.md).

Watchlist finishing (ADR 0068): `/watchlist/?since=last` filters on
`UserPreferences.watchlist_last_visit`, which only `POST action=seen` advances;
newer rows carry an unread chip. `/watchlist/feed/{token}/` is an RSS feed whose
hashed, revocable token is generated and revoked from the watchlist preferences
card; the URL is shown once with `no-store`. Rows offer `mark patrolled` and
`rollback` forms to callers holding the global rights, reusing the shared
`/patrol/{revision_id}` and `/rollback/{title}` views. The raw editor shows the
normalized title beside a rejected line and can watch every page linked from a
given source page through active `LinkBinding` projections.

## Scope

- Read paths use `apps.core.selectors` and the permission service; the app owns only
  presentation.
- History and search paginate at 50 rows; recent changes and the watchlist use the
  signed-in reader's preference limit (bounded to 1–500) and fall back to 50 for
  anonymous readers. The search form's `namespace` select filters results and is
  encoded in the pager prefix; when a query has fewer than three matches the
  route renders up to five close active titles as did-you-mean links.
  Suggestions scan a title-ordered first-character window plus a recent-titles
  window, each capped by `DJANKI_SEARCH_SUGGEST_SCAN_LIMIT` (default 2000), so a
  correct title pushed out of the recency window is still recalled. Result
  titles and excerpts run through
  `apps.search.services.highlight.highlight()`, which escapes content before
  wrapping matched query terms in `<mark>`; the template applies `|safe` only to
  that escaped helper output. See
  [ADR 0044](../../arch/decisions/0044-search-namespace-and-suggestions.md) and
  [ADR 0050](../../arch/decisions/0050-search-highlighting-and-opensearch.md).
- The special operation log is available at `/special/log/`; dedicated
  `/special/log/{type}/` pages filter the same `OperationLog` history with
  `target`, `performer` and `days`, 50 rows per page, a shared tab strip and
  event-cell links from the unified log. Visibility follows the shared
  `visible_log_history()` rules; the block log requires `user.block_user`.
- `Special:Block` renders action checkboxes, a one-title-per-line page textarea and a
  namespace multi-select. Leaving them empty creates a sitewide block; filling any of
  them creates partial `BlockRestriction` rows through the shared block service, so
  invalid titles/actions are reported on the form and nothing is written. The block
  and unblock pages render restriction badges (`action: …`, `page: …`,
  `namespace: …`) alongside the existing flags. `hide_user` cannot be combined with
  restrictions. See [ADR 0035](../../arch/decisions/0035-partial-blocks.md).
- `/special/rename-user/` shows the resolved account, validates through the shared
  account service and renders a post-save summary. It is gated by
  `user.change_user_rights` and listed in the Special:SpecialPages Tools section;
  the move-pages checkbox forwards to the atomic rename service (ADR 0042).
- Recent changes interleaves `Revision` rows with the operation-log rows for
  delete/restore, block/unblock, rights, upload, move and patrol. It understands
  `days`, `limit`, `namespace`, `user`, `tag`, `hideminor`, `hidebots`,
  `hideanons`, `hideliu`, `hidemyself`, `hidepatrolled`, `hidelog`,
  `hidecategorization`, `logtype=<delete|block|rights|upload|move|patrol>`,
  `since=last`, `from`, `to` and `subpageof`. The merge
  is newest first with revisions before log rows on an exact timestamp tie.
  Revision rows carry diff/history links, byte deltas,
  new/minor/bot/patrolled flags, change-tag chips, user/talk/contributions links
  and watchlist emphasis; log rows carry a log-type chip linking
  `/special/log/{type}/`, the action label, the shared operation-detail summary
  and a target link for page, file, revision or user targets. History rows also
  show tag chips. See
  [ADR 0037](../../arch/decisions/0037-recent-changes-log-rows.md) and
  [ADR 0067](../../arch/decisions/0067-recent-changes-filters-and-bookmarks.md).
- `from` and `to` accept an ISO-8601 timestamp or a `YYYY-MM-DD` date. `from` is an
  inclusive lower bound (date-only starts at the beginning of that day) and `to`
  an inclusive upper bound (date-only ends at the last instant of that day).
  Both are combined with the `days` window by taking the later lower bound, so a
  query never widens past the configured history. `DJANKI_RC_MAX_AGE_DAYS`
  (default 90, the `$wgRCMaxAge` equivalent) clamps `days` and the day options in
  the filter bar. An invalid timestamp or subpage title is a `400`.
- `subpageof=Title` keeps only changes to pages whose active primary title is
  `Title/...` in the same namespace. Matching uses the normalized title key with a
  slash boundary, so `Doc` matches `Doc/Child` but not `Docu`, `Doc` itself or
  `Talk:Doc/Child`. Page-target and revision-target operation-log rows follow the
  same rule.
- `hidecategorization` is the property-slot approximation of MediaWiki's flag:
  revisions whose main slot is unchanged (property-only edits, including the
  category membership change) are hidden while edits that also change body text
  remain. The comparison uses main `Content` ids, so paging and counts stay exact;
  other property-only edits such as alias changes are hidden too. Log rows are
  unaffected. See [ADR 0067](../../arch/decisions/0067-recent-changes-filters-and-bookmarks.md).
- `/recent-changes/feed/atom/` serves Atom 1.0 and `?format=atom` switches the RSS
  route to the same generator; both reuse `RecentChangesFeed`'s item rendering and
  anonymous visibility.
- Signed-in readers can save the current filter string under a name and attach one
  simple highlight rule (`title`, `namespace` or `tag` → CSS class). Saving is a
  CSRF-protected POST to `/recent-changes/`; unknown query keys are dropped and the
  CSS class must be a plain identifier. Applying a bookmark is an ordinary GET
  link with its stored query plus `highlight=<id>`; the page loads that row only
  for its owner and adds the class to matching table rows. Bookmarks are
  owner-scoped rows in `apps.user.models.RecentChangesBookmark` (migration
  `0017`), because `UserPreferences` has no JSON column and the model keeps the
  per-rule validation and uniqueness explicit. See
  [ADR 0067](../../arch/decisions/0067-recent-changes-filters-and-bookmarks.md).
- `group=page` groups the same visible stream by page or log target and pages
  over groups, not rows: `limit` becomes groups per page, each group shows its
  newest five rows and a no-JavaScript `details` "show all" disclosure, and
  the group order follows the newest row of each group. The scan is bounded to
  the newest 2000 merged rows; `truncated` reports when older matching rows
  fall outside it. All filters, byte deltas, tags, flags and visibility rules
  are shared with the flat view. See
  [ADR 0049](../../arch/decisions/0049-grouped-recent-changes-and-live-updates.md).
  The MediaWiki `list=recentchanges` adapter intentionally stays flat because
  the API has no grouped equivalent.
- The filter bar also carries a "Live updates" toggle. When armed,
  `djanki.js` polls `/recent-changes/updates/` every 30 seconds with the
  current filters and an ISO `since` cursor, stops while the document is
  hidden and shows a "new changes" notice with a refresh action. The endpoint
  requires `read`, returns at most 100 rows in a strict `timestamp > since`
  batch, and reuses the same visibility pipeline, so suppressed, deleted and
  hidden rows cannot leak (ADR 0049).
- Recent-changes log visibility follows the dedicated logs: delete/restore rows
  need the deleted-content right, deleted/suppressed targets follow the shared
  log selectors, every block row needs `user.block_user`, and hidden block
  targets render `(hidden)`. A change-tag filter applies to revision
  applications and therefore omits log rows. The RSS and Atom feeds use the same
  merge with anonymous visibility.
- For callers with `core.rollback`, history and recent changes render a
  CSRF-protected rollback form on a page's current revision. It posts
  `base_revid`, the target username and a safe `next` target to
  `/rollback/{title}`; success and domain failures appear as flash messages, and
  the service re-checks page protection, blocks and history before writing.
- Page moderation is browser-complete (ADR 0038). A permitted reader sees
  Delete and Protect in the page's More menu; file description pages expose the
  same links. Delete/undelete and protect reuse the service `base_revid` checks:
  a stale submission re-renders the form with `409` and writes nothing. Deleted
  titles are resolved through released `TitleBinding` history so the undelete
  form works after the active binding is gone; `/special/deleted-pages/` lists
  them for callers with `core.delete_page`, and a permitted reader visiting the
  missing title also gets a restore link. Readers without that right see an
  ordinary 404 and never a deleted title. Protection supports the MediaWiki
  edit/move/create triad; `open` removes a row and one optional expiry applies to
  every action in the submission.
- File management is browser-complete (ADR 0051). `/wiki/File:{name}` renders the
  newest 50 upload versions with a current marker and per-version download links,
  and offers an "Upload a new version" form whose hidden `base_revision` is the
  displayed file revision. A stale submission re-renders with `409`, keeps the
  posted file name and size in the notice and writes no version. Delete and
  undelete call `delete_file()` / `restore_file()`, moving the File row and its
  description page together and logging `file.deleted` / `file.restored`; Move
  calls `move_file()` so the binary and page rename atomically. A deleted file
  page 404s for readers, while callers holding the deleted-content review right
  see the retained versions and the restore link.
- For callers with `core.suppress_page`, history rows and revision permalinks
  render a CSRF-protected Suppress/Restore form posting `suppressed=true|false`
  (plus optional `reason` and safe `next`) to `/suppress/{revision_id}`. The
  service receives the page's current revision as `base_revid`, checks page
  protection and blocks, and resynchronizes projections when the current
  revision changes visibility. Readers without the right lose suppressed history
  rows, permalinks and a page whose current revision is suppressed.
- Edit, create and upload forms accept comma-separated change tags. Unknown or
  inactive tags re-render the form with the domain error and write nothing.
- `Special:Nuke` at `/special/nuke/` is available from the special-index Tools
  section to callers holding `core.delete_page`. A GET form supplies a title
  prefix, namespace, limit and reason; the preview lists every matched page and
  marks non-deletable rows with their skip reason. The preview itself never
  deletes. A CSRF-protected
  POST either deletes the checked `page_ids` (`scope=selected`) or every
  deletable match (`scope=all`) and renders a per-page success/failure table.
  The service re-checks the permission, protection, suppression and `base_revid`
  for every page; see [ADR 0043](../../arch/decisions/0043-nuke-mass-deletion.md).
- `Special:CiteThisPage` at `/special/cite-this-page/` renders copyable citation
  snippets for one page: plain text, wiki markup (`[[Title]]`) and a revision
  permalink containing the page title, revision id, site name (from
  `SiteConfig.site_name`) and the retrieval date. `page`/`title` selects the page
  and the optional `id` is an oldid (revid or `p{page_id}-r{number}` slug).
  Missing, deleted, suppressed or unreadable pages render the form with a 404
  message, and the template escapes every value. The special index links it from
  the Tools section; see [ADR 0053](../../arch/decisions/0053-pageimages-and-citethispage.md).

- `Special:CheckUser` at `/special/checkuser/` is a superuser-only investigation
  tool from the special-index Tools section. Separate forms look up a username,
  an IP address or a user agent; results show the newest events (bounded), IP and
  user-agent counts, and related accounts sharing those values. Invalid IPs and
  unknown accounts re-render the page with a message. Every recognized non-empty
  lookup is written to the operation log as `checkuser.lookup`, and the page
  states the retention window. See [ADR 0063](../../arch/decisions/0063-checkuser.md)
  and [the checkuser app](../checkuser/index.md).
- `Special:Export` at `/special/export/` is a read-only GET form. The caller
  supplies one title per line and/or a title prefix, a namespace and a page
  limit; the all-revisions checkbox switches from the current revision to every
  visible revision. A selection streams `application/xml` as an attachment from
  `stream_export()`; only pages and revisions the caller may read are included,
  and an anonymous caller needs `SiteConfig.anonymous_read`. A prefix of `Foo`
  matches `Foobar` (prefix, not word match). See
  [ADR 0054](../../arch/decisions/0054-xml-import-export.md).
- `Special:Import` at `/special/import/` is a CSRF-protected multipart form gated
  by `core.import_data`. It uploads one restricted MediaWiki XML file (10 MiB
  ceiling), lets the operator choose `no_overwrite`/`createonly` or `overwrite`,
  optionally assign free titles for taken names, and preview with a dry run. The
  result table reports one row per `<page>` with `created`, `updated`, `skipped`,
  `would_create`, `would_update` or `error` plus a message. Dry runs write
  nothing and log nothing; a real run records one `import.completed` operation
  event with counts only. Per-page edit permission, protection, blocks and hooks
  still apply because the service calls the ordinary page service. See
  [ADR 0054](../../arch/decisions/0054-xml-import-export.md).
- `Special:ReplaceText` at `/special/replace-text/` is a CSRF-protected POST form
  gated by `core.edit_page`. It collects a search and replacement, an optional
  namespace or category, regular-expression and match-case switches, a minor flag,
  an edit summary, change tags and a page limit. "Preview only (dry run)" is
  checked by default and writes nothing; the preview table shows each page's
  namespace, occurrence count, a context excerpt and whether the page is editable.
  Unchecking the dry run applies the replacement through the ordinary edit service
  and renders a per-page updated/skipped/failed table with revision ids and
  messages. Protected pages, pages the caller may not edit and pages that changed
  after the preview are reported instead of overwritten; per-page transactions keep
  successful edits committed. See
  [ADR 0066](../../arch/decisions/0066-replace-text.md).
- `Special:Tags` lists the tag registry with name, display name, description,
  active state, usage count, definer and definition time, filtered by `q` and
  `active`. The listing is readable with `core.read`. For callers holding
  `core.manage_change_tags`, the page also renders a CSRF-protected definition
  form and per-row activate/deactivate buttons; the service enforces the
  permission again. Deactivation keeps every historical application. See
  [ADR 0034](../../arch/decisions/0034-tag-administration.md).
- `Special:Interwiki` lists every prefix, its URL template, language, local flag
  and update time. The listing needs only `core.read`; `core.edit_interface`
  holders also get a CSRF-protected add/update form and a delete button per row.
  Both the Tools entry and every POST are gated by the same right, and the
  service records each write in the operation log. Page rendering loads the
  cached map through `interwiki_render_map()` and passes it to
  `render_wikitext()`, so `[[prefix:Target]]` becomes an external link. See
  [ADR 0048](../../arch/decisions/0048-interwiki-map.md).
- Preferences are stored in `apps.user.models.UserPreferences`; the timezone is
  activated by `apps.user.middleware.UserTimezoneMiddleware` from the session.
  The watchlist section also exposes the opt-in `watchlist_email` checkbox and a
  private feed card that generates or revokes the token-authenticated RSS URL; the
  generated URL is shown once with `Cache-Control: no-store`. Mail is
  still gated by the email section's `email_allow`, a confirmed address and the
  site email switch. The language field accepts every code in `settings.LANGUAGES`;
  a Chinese regional code persists as-is, activates its script catalogue and drives
  content conversion on subsequent requests. `/preferences/?section=gadgets`
  stores the complete enabled gadget set in `UserPreferences.gadgets` (JSON,
  `null` = use the definitions' defaults). See ADR 0075.
- The footer language form posts the regional code and `next`; the selected
  option and the visible variant label come from
  `common.zh_variant.language_options()`. No JavaScript is involved.
- `/preferences/?section=sessions` renders active devices and recent auth events from
  `apps.user.services.sessions`, with POST actions `revoke` and `revoke_others`.
  `/preferences/?section=tokens` creates, rotates and revokes API tokens. The bot
  card is a shared partial (`webui/_bot_credentials.html`) rendered by preferences
  and by `/special/bot-passwords/`: creation requires `user.bot`, while listing and
  revocation stay available after that right is removed. Every preferences or
  bot-passwords response that carries a generated token or secret (create, rotate
  and create-bot) is rendered with `Cache-Control: no-store`; the value is never
  redirected, stored in the session, written to a message or placed in a log.
  Both sections receive dictionaries without `session_key`, token `key` or
  `password_hash`.
- Sign-in offers the default browser-session tier and the remembered 30-day/90-day
  tier. `SessionSecurityMiddleware` enforces both, adopts pre-deploy sessions, and the
  login form rotates the session key as part of Django's normal `login()` flow.
- Two-factor sign-in is a second step on `/login/` (ADR 0064). After a correct
  password for an enrolled account, the view stores a five-minute pending record in
  the session and renders `TOTPCodeForm`; `login()` is not called until a TOTP or
  one-time recovery code matches. Five wrong codes or `?restart=1` abandon the
  pending step, and wrong codes count toward the existing identifier failure limit.
  The first form keeps its generic password error, so a wrong password cannot be
  distinguished from an unknown account.
- `/preferences/?section=security` manages the factor. "Set up" shows the base32
  secret and `otpauth://` provisioning URI plus a confirm form; confirmation shows
  ten plaintext recovery codes exactly once. The enabled state shows how many codes
  remain, offers CSRF-protected disable (password + TOTP or recovery code) and
  regenerate (password + current TOTP code). Every response carrying the secret or
  recovery codes uses `Cache-Control: no-store`; no secret is stored in the session,
  a message or an auth event.

## Tool special pages

Five editor/debugging tools share the special-page shell and add no model or
permission; see [ADR 0058](../../arch/decisions/0058-special-tool-pages.md).

- `Special:MergeHistory` at `/special/merge-history/` requires `core.delete_page`
  to open. A GET with `source` and `destination` lists the source revisions older
  than its current revision; a CSRF-protected POST submits `cutoff_revid`,
  `base_revid` and a reason to `merge_history()`. The service moves the chosen
  prefix to the front of the destination history, renumbers and re-parents the
  revisions atomically, leaves the destination's current content untouched, and
  soft-deletes the source. Moved revisions must be older than the destination's
  oldest revision and the cutoff must be older than the source's current
  revision; violations render a validation error. The route is linked from the
  special index only for callers with `core.delete_page`.
- `Special:ComparePages` at `/special/compare-pages/` accepts `page1`/`page2` or
  explicit `rev1`/`rev2` revids or slugs. It checks read permission and revision
  visibility on both sides and renders the main-slot unified diff from
  `diff_revisions()` as two aligned columns.
- `Special:ExpandTemplates` at `/special/expand-templates/` is a POST form that
  calls `expand_templates_with_tracking()` and shows the expanded wikitext and
  tracking categories. It saves nothing, applies the normal template budgets and
  caps input at 200,000 characters.
- `Special:Purge` at `/special/purge/` re-renders the page's current revision and
  discards the output. Djanki has no persistent page render cache yet, so the
  response says there was no cached entry to invalidate and the page will be
  rebuilt on the next read.
- `Special:ApiHelp` at `/special/api-help/` links `/api/docs/` and lists the
  accepted `action` choices, query props, revision props, image props, meta
  modules, list modules and tag props derived from `MediaWikiActionSerializer`.
  The MediaWiki-style `/wiki/Special:...` aliases redirect to these routes, and
  `Special:Purge` preserves its query string.

## Presentation

All templates extend `webui/base.html` through
`{% extends base_template|default:"webui/base.html" %}`; the
`fragment_base` context processor substitutes `webui/_fragment.html` when a request
carries `X-Djanki-Fragment: 1`, which is how History API navigation fetches the content
region alone (ADR 0017).

- `static/webui/djanki.css` holds the design system: tokens, layout and components,
  organised in cascade layers (`reset`, `tokens`, `base`, `layout`, `components`,
  `utilities`) so no selector fights another. The shell is a sticky search header,
  a grouped navigation sidebar (a drawer below 64rem), a reading column with an
  optional margin outline, and a footer with the language switch. Layout rules
  use logical properties, so the shell mirrors when `<html dir="rtl">`; a scoped
  `[dir="rtl"]` block covers the remaining physical values, directional icons
  (`icon--directional`) and the LTR source/code surfaces. Print rules keep the
  reading direction while source blocks stay LTR.
- `static/webui/djanki.js` adds a remembered light/dark theme, the mobile drawer and
  disclosure behaviour, heading anchors and the margin outline, the editor toolbar
  and preview, upload drag-and-drop, removable property rows, same-origin History
  API transitions, and the recent-changes live poll (30 seconds, paused while the
  document is hidden). Every feature is optional.
- `static/webui/fonts/` self-hosts Literata and Schibsted Grotesk (OFL, latin and
  latin-ext woff2). CJK falls back to the platform's serif/sans stack.
- `templatetags/webui_tags.py` also exposes `{% icon "name" %}`; symbols live in
  `webui/_icons.html` as one inline SVG sprite, so an icon needs no network request
  or icon font.
- The footer language form posts to Django's `set_language` with `next`; a signed-in
  reader's `UserPreferences.language` still wins on the next preference save. The
  select lists English plus the eight Chinese options with native labels, and
  `page_language` keeps the regional code (for example `zh-tw`) on `<html lang>`
  even though Django reads the `zh_Hant` catalogue. `<html dir>` comes from
  `common.text_direction.direction_for_request`; the preference control is in
  the profile section, and `?text_direction=rtl` previews the mirrored shell.
- Read views call `convert_markup()` before rendering and `convert_html()` after
  the `render.html` filter; `common.zh_variant` protects link targets, templates,
  URLs, HTML tags/attributes and code. Module-namespace pages remain escaped Lua
  source and are never converted.
- `seo.py` derives the meta description, canonical URL and `Article` JSON-LD from the
  rendered page; `context_processors.page_meta` supplies the canonical URL and language.
- `templatetags/webui_tags.py` provides `diff_rows`, which classifies unified-diff lines
  for the diff view.
- Interface text renders through `{% ui %}` from `apps.interface`; the English
  source string is the default and gettext msgid, while `Djanki:<key>` pages
  override it (the legacy `MediaWiki:` prefix remains an alias). Form labels use
  `ui_lazy` for the same behavior. Every new `{% ui %}`
  string must also be added to `locale/zh_Hans/LC_MESSAGES/django.po`; the extractor
  keeps `apps/interface/contracts/messages.json` in sync.
- `base.html` injects `Djanki:Common.css` and `Djanki:Common.js` through
  `{% block site_styles %}`/`{% block site_scripts %}`; `{% block head_extra %}`
  remains a free insertion point. Navigation lives in `webui/_site_nav.html`: the
  context processor supplies `sidebar_nav` from the page `Djanki:Sidebar`, and
  the partial falls back to its built-in Explore/Contribute/Mine/Tools groups when
  that page is absent or invalid. Both the desktop `<aside>` and the header
  drawer include the same partial, so they always show the same tree. Interface
  administrators get an "Edit sidebar" link to `/edit/Djanki:Sidebar`. See
  [ADR 0076](../../arch/decisions/0076-editable-sidebar.md).

The full design rationale — tokens, breakpoints, and why each component exists — is in
[design/index.md](design/index.md).

## Editor assistance and media viewer

The content editor keeps its server-rendered form as the source of truth. The
progressive additions in `static/webui/djanki.js` never create a second editing
surface and every one of them can disappear without blocking a save:

- **Syntax overlay.** A `<pre class="editor-highlight">` sits behind the main
  textarea. The textarea's text is made transparent only after the client has
  built the overlay (`.editor-surface.has-highlight`), so a reader without
  JavaScript still sees ordinary editable text. The highlighter is a small
  regex tokenizer, not a parser: it colours Markdown and wikitext headings,
  lists, links, `{{templates}}`, tags, bold/italic spans, inline code, fenced
  code and comments. The overlay is `aria-hidden="true"`; it is a visual aid
  only. JavaScript copies the textarea's `clientWidth`/`clientHeight` and scroll
  offsets onto the overlay so wrapping, caret position and scrolling stay
  aligned, including after a vertical resize or a font load.
- **Find and replace.** Ctrl/Cmd+F inside the editor opens a panel with
  next/previous, replace and replace all. Matching is case-insensitive and uses
  the original string offsets, so non-ASCII text is not re-indexed. Edits go
  through `document.execCommand("insertText")` when available, falling back to
  `setRangeText`; this keeps native textarea undo where the browser supports it.
- **Template insertion.** The toolbar's `{{T}}` button opens a native `<dialog>`
  (ADR 0073). The editor types or picks a Template title, gets prefix
  suggestions from the Template namespace, and fetches that template's
  TemplateData to render one parameter field per documented entry (label, type,
  required, default, aliases and description). Insert builds
  `{{Name|param=value|...}}` at the captured selection. The last eight used
  templates are remembered in `localStorage`. Without JavaScript, a missing
  TemplateData block, an offline fetch or a browser without `showModal()` the
  dialog stays out of the way and insertion falls back to `{{Template}}`; the
  ordinary form POST is never affected.

The editor still supports the existing Write/Preview tabs, Ctrl/Cmd+Enter
publish and the unsaved-change guard.

### Media viewer

Rendered content images can open a MultimediaViewer-style lightbox. The shared
`webui/_media_viewer.html` partial is a native `<dialog>` included by
`base.html`; without JavaScript it stays closed and images keep their ordinary
behaviour. `image_render_maps()` in `apps/file/services/files.py` returns both
the renderer's existing name→URL map and a second inline-URL→metadata map
(primary file name, description-page URL and download URL). The page, file and
revision views pass that map to `{{ media_map|json_script:"djanki-media-map" }}`;
the preview endpoint returns the same object in its JSON.

`initMediaViewer()` matches each `.prose img` against the map and adds a small
"view" button. Images that are not inside a link also open the viewer on click,
Enter or Space. Images inside links keep the link as the primary action: the
view button is rendered beside the anchor rather than nested inside it. The
dialog shows the full inline image, the caption or alt text, a file-page link
and a download link when the map has them; external Markdown images still get a
basic viewer without those links. Escape, the close button and a backdrop click
close it. Native `showModal()` supplies the focus trap and focus restoration;
browsers without it get an equivalent manual Tab trap.

**Security note.** Syntax highlighting and the media viewer are client-side
presentation. The overlay builds its HTML from escaped text and never executes
source markup, but it is not a sanitizer or a security boundary. Untrusted
content is still escaped by the server renderer (`apps/parser/render.py`), and
the lightbox uses URLs and labels the server produced. No CDN, frontend
framework, build step or new dependency is involved.

## TemplateData

Template-namespace pages get two TemplateData surfaces (ADR 0052):

- The reading view renders a read-only section with the description and a
  responsive parameter table (name, label, type, required, default, aliases).
  The raw JSON block is stripped before rendering, so it never appears as page
  text, is never expanded as wikitext and does not reach the transclusion or
  tracking-category paths. A malformed block shows a validation notice instead
  of crashing the page.
- `/templatedata/{title}` (route `wiki-templatedata`, linked from the page action
  menu) is a structured editor with a description field and repeated parameter
  rows (name, label, type, aliases, description, default, example, required) plus
  add/remove controls. It posts through `TemplateDataForm` and
  `set_templatedata()`, so CSRF, edit permission, protection and the
  `base_revid` conflict check behave like the content editor. A stale revision
  re-renders with a 409 conflict notice; unsupported keys already in the block
  (`format`, `maps`, `suggestedvalues`, future keys) are preserved on save.
- Template insertion in the content editor now reads this parameter metadata.
  The toolbar dialog fetches `GET /api/v1/templates/{lookup}/templatedata`,
  renders the documented fields and builds a named-parameter call; Template-title
  suggestions come from opensearch with `namespace=10`, and recent templates are
  kept in `localStorage`. A template without a block, an offline fetch or a
  browser without native `<dialog>` still inserts a plain `{{Name}}` call, and
  no-JavaScript editing is unchanged. See
  [ADR 0073](../../arch/decisions/0073-template-insertion-and-suggestion-recall.md).

## Notifications and thanks

The header shows a bell with an unread badge for signed-in readers. Clicking it
opens `/notifications/`, the private list backed by `apps.echo`: newest first,
50 per page, with an `?unread=1` filter, per-row mark-read forms and a
mark-all-as-read form. The preferences page gains a Notifications section that
edits the in-app delivery switch. The context processor
`apps.echo.context_processors.notification_count` supplies the badge count to
every server-rendered page.

Revision pages, page history and recent-changes rows render a thank form for
signed-in readers when the revision is visible and was authored by another
account. The action posts to `/thanks/{revision_id}` (`wiki-thank-revision`);
the service in `apps.echo.services.thanks` enforces the one-thanks-per-actor
rule and records the notification and `revision.thanked` operation log. A
revision the reader already thanked shows a `thanked` chip instead of the form.

## Gadgets

`/preferences/?section=gadgets` lists the valid gadget definitions from
`apps.interface.services.gadgets` with a checkbox each. The initial state is the
effective selection (defaults when the account has never saved the section), and
saving writes the complete checked set to `UserPreferences.gadgets`. An empty
set turns every gadget off, including defaults. The section shows a "no gadgets
available" message when the registry is empty.

The base template injects the enabled concatenated styles after `Common.css` and
the scripts after `Common.js`; both are trusted interface-administrator content
and are not escaped. `request_targets()` chooses the desktop or mobile bucket
from the user agent. Defaults also reach anonymous readers, while an opt-in
gadget needs an authenticated preference row. Pages remain ordinary
server-rendered HTML, so a no-JavaScript reader loses only the gadget behaviour.
`/special/gadgets/` is the validator surface for `core.edit_interface` holders.

## Interfaces

- Consumes: `resolve_title`, `resolve_revision`, `get_revision_state`, `page_history`,
  `visible_pages`, `search_documents`, `search_snippet`, `search_suggestions`,
  `highlight`, `render_wikitext`,
  `permissions.can`, `register_user` and `SiteConfig.get_solo`; variant display
  uses `common.zh_variant.convert_markup`/`convert_html`/`variant_for_request`.
- `apps.webui.middleware.ChineseVariantMiddleware` records the requested variant
  and activates `zh_Hans`/`zh_Hant` after `LocaleMiddleware`.
- Renders through Django templates under `apps/webui/templates/webui/`.

## Non-goals

- The app owns no domain write logic; edit submissions call the core service.
- No client-side framework; server-rendered HTML first.

## Native governance UI (ADR 0078, issue #27)

`/admin/` stays retired. `views/governance.py` provides the permission-gated
special pages: `/special/site-config/` (site switches + DB blacklists,
`core.manage_site_config`), `/special/account-admin/` (create/delete
accounts and revoke other users' tokens, bot credentials and sessions,
`user.change_user_rights`), `/special/redirects/` (manual redirects;
`?redirect=no` views/edits the source page), `/slots/{title}` (every
revision slot, with add/edit/remove for additional slots),
`/special/binding-history/` and `/special/tag-audit/` audit lists, plus
POST toggles for page suppression, revision `deleted` and post-hoc revision
tags. The move form exposes title-swap, CheckUser events can be hidden from
the lookup page, `Special:Version` shows plugin/hook diagnostics to
site-config managers, and page heads carry `og:image` from the
representative image.
## Issue #29 wiring notes

Save-time signature expansion (`~~~`/`~~~~`/`~~~~~`) lives in
`apps.core.services.signatures` and runs in the page create/edit services,
skipping `<nowiki>`/`<pre>`/code spans. The TOTP enrollment QR code is
rendered by the dependency-free byte-mode encoder in
`apps.core.services.qrcode_svg` (error level M, versions 1-10). Browser
search accepts repeated `namespace` parameters, `/opensearch.xml` serves the
OpenSearch description document, and listing parameters render select
controls when `apps.special.services.listings.param_choices` derives choices
for them (namespace, group, protection action/level, expiry, and similar
enumerations). Notifications support `?type=` filtering and an
`action=open` POST that marks the row read before redirecting to its target.
