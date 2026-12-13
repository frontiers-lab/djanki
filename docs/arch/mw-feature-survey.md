# MediaWiki feature survey and Djanki gap analysis

Date: 2026-12-13
Status: living document
Baseline: `2bf3281` (`main`)
Sources: MediaWiki.org manual and API documentation, and an audit of this repository.
The MediaWiki.org pages could not be fetched from the audit environment; their
content is represented from the previously recorded survey and the manual's
stable feature set.

This document records the MediaWiki feature surface, what Djanki implements and
what remains missing. Earlier revisions tracked a "before/after module" rollout;
that history now lives in [the ADRs](decisions/index.md) (0019–0037), so every
row below describes the current tree.

Legend:

- **Implemented** — present and exercised by tests.
- **Partial** — a working subset exists; the missing part is named.
- **Gap** — absent.
- **Out of scope** — needs a subsystem Djanki deliberately does not have.

## 0. Summary: what is still missing

Highest-value gaps, in rough priority order. The detailed evidence is in the
sections below.

1. **Browser administration actions.** Delete, undelete, protect, revision
   suppression/delete and merge-history have services and (mostly) API routes but
   no browser UI. File pages also lack version history, "upload a new version",
   delete/protect and usage lists.
2. **Action-API fidelity.** The adapter implements 16 actions and a small query
   subset. It lacks `formatversion`, `maxlag`, `assert`, `meta=tokens`, `generator`,
   `titles=`/`pageids=`/`revids=`, multi-module composition, XML/PHP formats and
   MediaWiki's error envelope, and several entire modules (`compare`,
   `expandtemplates`, `purge`, `opensearch`, `feedwatchlist`, `revisiondelete`,
   `import`, `mergehistory`, `filerevert`, `imagerotate`, login family).
3. **Parser and renderer coverage.** No `<ref>`/footnotes, `<nowiki>`/`<pre>`,
   math, galleries, `<hr>`, blockquotes, raw HTML, heading anchors/TOC, section
   transclusion or table `rowspan`/`colspan`/`style`; image sizing is `NNpx` only;
   red links and the pipe trick are absent.
4. **Search.** No did-you-mean, phrase/boolean/fuzzy/wildcard operators, namespace
   filter in the search UI, highlighting markup, ranking profiles, `opensearch`, or
   history/file indexing.
5. **Files and media.** No server-side thumbnail generation/resizing, EXIF or
   dimensions, galleries, audio/video playback, chunked/stash upload, upload by
   URL, file revert/image rotation, or file-deletion UI.
6. **Recent changes and watchlist.** No grouped-by-page view, live updates, saved
   filter bookmarks, highlighting rules, `from`/`to`, `subpageof`,
   `hidecategorization`, `$wgRCMaxAge`, raw watchlist editing, watchlist expiry,
   watchlist feed, or watchlist "changes since last visit".
7. **Missing special pages.** Around 30 core pages have no Djanki equivalent,
   including Export/Import, MergeHistory, PrefixIndex, RandomInCategory,
   TrackingCategories, UnpatrolledPages, UploadStash, ApiHelp and DeadendPages.
8. **Platform services.** No job queue, parser cache, object cache, interwiki map,
   CAPTCHA, per-action rate limits, AbuseFilter, CheckUser, 2FA, OAuth provider,
   CentralAuth, Echo/thanks, gadgets, VisualEditor/Parsoid, Wikidata or Translate.
9. **Bundled extensions and skins.** MediaWiki's official tarball ships around 30
   extensions and four skins. Djanki has no extension loader, so it reimplements a
   few natively (CategoryTree) or partially (ParserFunctions, Scribunto,
   LoginNotify, TextExtracts, WikiEditor) and lacks the rest, including Cite,
   ConfirmEdit, Math, VisualEditor, SyntaxHighlight, TemplateData and all alternate
   skins.
10. **Smaller parity items.** User rename, watcher counts, per-row history byte
   sizes, contributions month/top filters, `$wgRateLimits`, friendlier permission
   errors, subsequent-IP autoblocks, interlanguage links, editable sidebar, plural
   override syntax, RTL and alternate skins.

## 1. Reading, editing and content

| Area | MediaWiki behaviour | Djanki status |
| --- | --- | --- |
| Namespaces | Standard namespaces, talk namespaces, aliases, custom namespaces | **Implemented** for 18 built-in namespaces (including Module 828) and `DJANKI_NAMESPACES` overrides; namespace **aliases** are a **Gap** (localized names are possible only through the config override) |
| Talk pages | Article/user/project talk namespaces, signatures, discussion flow | Talk namespaces are ordinary editable pages and user-talk links exist; Flow/StructuredDiscussions is **out of scope** |
| Redirects | Redirect pages, redirect-to-section, category redirects, double/broken redirects | Redirects, canonical aliases, move-created redirects, double/broken listings and file-page redirect chains are **implemented**; redirect-to-section and category redirects are **Gaps** |
| Page views | Namespaces, section anchors, printable view, `action=render` | Read/render/redirect/permalink/`?oldid=` are **Implemented**; heading anchors, TOC and a dedicated printable view are **Gaps** (a print stylesheet exists) |
| Editing | Wikitext, summary, minor flag, preview, show changes, section editing, edit notices | Main-slot editor with summary, minor, tags and server-rendered preview is **Implemented**; show-changes, section editing and edit notices/preload are **Gaps** |
| Edit conflicts | Three-way merge UI, section-level conflict | `base_revid` conflicts with draft preservation are **Implemented**; a whole-page wikitext diff3 UI is a **Gap**; paragraph-level three-way merge with per-paragraph proposals is **implemented** as a Djanki-specific alternative |
| History | Per-page history, byte sizes, tags, patrol markers, revision deletion | History with permalinks, tags, patrol/suppression chips and rollback is **Implemented**; per-row byte sizes, `cur`/`prev` pairs, date grouping and mass compare are **Gaps**; revision suppression exists only as a service flag (see below) |
| Diffs | Wikitext diff, rendered diff, mobile diff | Unified text diffs and semantic property diffs are **Implemented**; rendered diff and mobile diff are **Gaps** |
| Revision deletion | Per-field revision delete (content/comment/user), restore, log | A revision-level `suppressed` flag and `suppress_revision()` service exist, but there is no per-field revision delete, no REST/MediaWiki/UI surface, and page-level `is_suppressed` is never written — **Partial/Gap** |
| Page props | `__NOINDEX__`, `__NOTOC__`, display title, default sort, page props API | `DISPLAYTITLE`/`DEFAULTSORT` are swallowed without projection, and there is no page-props table/API — **Gap** |
| Content models | Wikitext, CSS, JS, JSON, Scribunto modules | Main slot supports markdown/wikitext/text; additional named slots accept any model, but CSS/JS/JSON are not editable page models and Lua modules are ordinary textual pages rather than a distinct `Scribunto` model — **Partial** |
| Markdown | Not native in MediaWiki | **Implemented** as Djanki's default content model (ADR 0015) |
| Category pages | Category pages, hidden/tracking categories, sort keys, intersection | Projection, sort keys, hidden/tracking categories, member editing, subcategory listings and moves are **Implemented**; category redirects, intersection and RC category-change rows are **Gaps** |
| Files | Upload, description pages, thumbnails, history, usage | **Partial**; see §5 |
| Search | Full-text, suggestions, namespace filters, prefix search | **Partial**; see §6 |
| Interlanguage links | Language links and language selector | **Gap** (interface-language switching exists) |
| Interwiki links | Interwiki prefixes and maps | **Gap** |
| Interface messages | `MediaWiki:` namespace, `editinterface`, language subpages, Common CSS/JS | **Implemented** (ADR 0019); `MediaWiki:Sidebar`, gadgets and plural override syntax are **Gaps** |
| Magic words / behaviour switches | Full magic-word and `__TOC__`/`__NOEDITSECTION__` set | A 14-word subset is **implemented**; the rest is a **Gap** (see §4) |
| Extensions and hooks | `$wgHooks`/HookContainer, extension registration | In-process typed action/filter contracts and a plugin host are **Implemented** (ADR 0020); out-of-process extensions are **out of scope** |
| Page assessment / flagged revisions | Pending changes, stable versions | **Out of scope** (needs a review queue) |
| Visual editor | VisualEditor/Parsoid | **Out of scope** |
| Structured discussion | Flow | **Out of scope** |

## 2. Page management

| Feature | MediaWiki | Djanki |
| --- | --- | --- |
| Move/rename | Move with redirect, suppress redirect, swap, move talk/subpages | **Implemented** for rename, optional redirect, suppress-redirect and swap at the service/API level; the browser does not expose swap, and moving talk/subpages together is a **Gap** |
| Delete/undelete | Soft delete, selective revision restore, batch delete, reason | Soft delete/restore with reasons, `base_revid` and title-binding history are **Implemented**; whole-page only, no browser UI, no selective revision restore and no batch delete — **Partial** |
| Protect/unprotect | Edit/move/create protection, cascading, expiry, log | Service, REST, action API, protection log and expiry notices are **Implemented**; cascading protection is bounded to template bindings, and there is no browser protect form — **Partial** |
| Revision suppression | Hide revisions and log entries, per-field | Service flag only; no UI/API — **Partial** |
| Merge history | Merge page histories | **Gap** |
| Import/export | XML dumps, Special:Import/Export | **Gap** |
| Page language / display title | `setpagelanguage`, `DISPLAYTITLE` | **Gap** |
| Subpages | Subpage links, subpage protection/listing, `subpageof` | Subpage-shaped titles work as ordinary titles; subpage links, subpage protection and `subpageof` filtering are **Gaps** |
| Page info | `action=info`, protection, watchers, page props | Special page and API info are **Implemented**; watcher counts and page props are **Gaps** |
| Pending changes | Review before publication | **Out of scope** |
| Page assessments | Assessment badges | **Out of scope** |

## 3. Parser and renderer

### 3.1 Parsed facts

`parse-v1` emits redirect targets, internal-link targets, template targets,
section headings, category links, file links and external links. It does **not**
emit template parameters, category sort keys, file captions/options, link
fragments (fragments are left on the target), section levels or infobox data.

### 3.2 Wikitext constructs

| Construct | Djanki status |
| --- | --- |
| Headings `==…==`, lists, definition lists, tables, captions | **Implemented**; headings have no `id` anchors and no TOC |
| Internal links, external `[http(s)…]` links, category/file semantics | **Implemented**; red-link styling, pipe trick, link trails and broken-link tracking are **Gaps** |
| Bold/italic apostrophes | **Implemented** |
| Nested tables and `class`/`id` attributes | **Implemented**; `rowspan`, `colspan`, `style`, `scope` and other attributes are **Gaps** |
| Templates, parameters, parser functions, `#invoke` | **Partial**; see §4 |
| `<ref>`, `<references/>`, footnotes | **Gap** |
| `<nowiki>`, `<pre>`, `<code>`, `<math>`, `<gallery>`, `<br>`, `<hr>`, `<sup>`/`<sub>` | **Gap** (all source HTML is escaped) |
| Blockquotes, horizontal rules, signatures/timestamps | **Gap** |
| Images | Mapped uploaded files render as `<img>`; `thumb`/caption and numeric `NNpx` are **Implemented**; `frame`, `frameless`, `upright`, border and alignment are parsed but ignored, and non-numeric sizing is a **Gap** |
| Section transclusion (`#lst`, labelled-section transclusion) | **Gap** |
| Raw HTML / sanitized HTML channel | **Gap** (requires render-v2; `mw.html` is deferred) |

### 3.3 Renderer and contracts

The renderer escapes all source HTML and emits a fixed element set. The Python
and Rust renderers pass the checked-in render-v1 fixture, but both share the
same construct gaps above. Markdown rendering is CommonMark with raw HTML
disabled, wiki links and CJK-safe emphasis; GFM tables, strikethrough and task
lists are not enabled. There is no parser cache; every page render parses and
expands templates again.

## 4. Templates, parser functions and Lua

**Transclusion limits:** nesting 10, 200 expansions, 500 000 expanded characters
and a wall-clock budget (`DJANKI_TEMPLATE_CPU_SECONDS`, default 2 s). Cycles,
depth exhaustion, Lua errors and budget aborts produce tracking categories;
expansion/size exhaustion keeps partial output without a tracking category.

**Parser functions implemented:** `#if`, `#ifeq`, `#switch`, `#expr`,
`#ifexpr`, `#iferror`, `#titleparts`, `#time`, `#ifexist`, plus `#invoke`.
`DEFAULTSORT` and `DISPLAYTITLE` are swallowed to empty text. Other
`#functions` render empty.

**Parser functions and constructs absent:** `#tag`, `#rel2abs`, `#language`,
`#formatnum`, `#dateformat`, `#plural`, `#grammar`, `#gender`, `#int`, `#msg`,
`#raw`, `#subst`/`safesubst`, `#section`/`#lst`, `#babel`, `#widget`, `#loop`
and extension functions.

**Magic words implemented:** `!`, `PAGENAME`, `FULLPAGENAME`, `NAMESPACE`,
`BASEPAGENAME`, `SUBPAGENAME`, `SITENAME`, `NUMBEROFPAGES`, `NUMBEROFFILES`,
`CURRENTYEAR`, `CURRENTMONTH`, `CURRENTMONTHNAME`, `CURRENTDAY`, `CURRENTTIME`.
Absent include `NUMBEROFARTICLES`, `NUMBEROFEDITS`, `NUMBEROFUSERS`,
`CURRENTDAYNAME`, `CURRENTTIMESTAMP`, all `LOCAL*` words, `REVISIONID`,
`SUBJECTPAGENAME`, `TALKPAGENAME` and behaviour switches such as
`__NOTOC__`/`__NOEDITSECTION__`.

**Lua libraries implemented:** `mw.text` (trim/lower/upper/len/sub/ucfirst/
lcfirst/split), a small `mw.ustring`, `mw.title.new` with a subset of fields,
`mw.site` (siteName/currentVersion/stats), `mw.log`, `mw.language` (content
language, `new`/`getLanguage`, RTL/direction, `formatNum`, `plural`,
`ucfirst`/`lcfirst`), and the frame API (`args`, `getParent`, `getTitle`,
`expandTemplate`, `callParserFunction`). `mw.html` is deferred. Absent:
`mw.uri`, `mw.base64`, `mw.loadData`, `mw.getCurrentFrame`,
`mw.incrementExpensiveFunctionCount`, `mw.clone`, most of `mw.ustring`
(pattern functions), `mw.title.makeTitle`/`getCurrentTitle`, `mw.site.namespaces`
and interwiki maps, and `require`/`libraryUtil`.

Template `/doc`, `/sandbox` and `/testcases` subpages get no special handling;
template substitution (`{{subst:…}}`) is not implemented; missing templates are
silently omitted without a red link or tracking projection.

## 5. Files and media

| Feature | Djanki status |
| --- | --- |
| Upload | Any file type, MIME guessed, 20 MiB default limit, SHA-1, opaque storage keys; **Implemented** |
| Downloads | Attachment by default; inline only for PNG/JPEG/GIF/WebP/AVIF — **Implemented** |
| Thumbnails and resizing | **Gap**: no server-side thumbnail generation; the renderer emits the original URL plus a `width` attribute |
| EXIF, dimensions, media metadata | **Gap** |
| File history | Immutable revisions and an API metadata list; no browser version list or "upload a new version" (the browser view omits the required base revision) — **Partial** |
| File redirects | Description-page redirect chains are followed (5 hops); file title swaps are unsupported — **Partial** |
| Licensing | Free-text description/license/author/source and license presets; no license templates, validation or machine-readable license URL — **Partial** |
| Galleries | **Gap** |
| Audio/video playback, TimedText | **Out of scope** |
| Chunked/stash upload, upload by URL | **Gap** |
| File revert / image rotation | **Gap** |
| File delete / protect UI | **Gap** |
| File usage | `FileUsageBinding`, `prop=fileusage`, special listings — **Implemented**; browser usage lists are a **Gap** |
| Image maps | Linked files render as images through a filename map; the MediaWiki ImageMap extension is **out of scope** |

## 6. Search

| Feature | Djanki status |
| --- | --- |
| Index synchronization | Transactional on revision writes, excludes the MediaWiki namespace and hidden content; **Implemented** |
| Query semantics | Case-insensitive substring over title, text and properties; **Implemented** (limited) |
| Ranking | Title match first, then recency; contract does not fix order — **Implemented** |
| Rebuild/check, remote Rust search service | **Implemented** |
| Prefix, phrase, boolean, fuzzy, wildcard search | **Gap** |
| Namespace filter in search UI/API | **Gap** (only the MediaWiki namespace is excluded) |
| Did-you-mean / suggestions / `opensearch` | **Gap** |
| Highlighting, snippets with `<mark>` | Plain-text snippets only — **Gap** |
| Relevance scoring (TF-IDF/BM25), profiles, facets | **Gap** |
| Historical revision and file-metadata indexing | **Gap** |
| Interwiki search | **Gap** |

## 7. Categories

| Feature | Djanki status |
| --- | --- |
| Category pages and member listings | **Implemented**, including missing-category pages with members |
| Sort keys and default sort key | **Implemented** (denormalized on `CategoryBinding`) |
| Hidden and tracking categories | **Implemented** (`__HIDDENCAT__`, script-error/template-loop tracking) |
| Subcategories and category tree | **Implemented** (tree depth 5) |
| Member counts and category API | **Implemented** |
| Category redirects | **Gap** |
| Category intersection | **Gap** |
| Category-change rows in recent changes (`hidecategorization`) | **Gap** (categories are a property slot, not separate RC rows) |

## 8. Recent changes

| Area | Djanki status |
| --- | --- |
| Filters | `days`, `limit`, namespace, user, tag, hide minor/bots/anons/logged-in/self/patrolled/log, since-last-visit, log type — **Implemented** |
| Row content | diff/hist links, byte delta, new/minor/bot/unpatrolled flags, tags, user/talk/contributions links, watch emphasis, log rows — **Implemented**; per-row byte **size** is not shown |
| Presentation | Flat table, responsive; RSS feed — **Implemented** |
| Grouped-by-page / enhanced view | **Gap** |
| Live updates | **Gap** |
| Saved filter bookmarks | **Gap** |
| Highlighting rules | **Gap** |
| Atom feed | **Gap** (RSS only) |
| `from`/`to` timestamp window | **Gap** (`days` covers the common case) |
| `subpageof` | **Gap** |
| `hidecategorization` | **Gap** |
| `$wgRCMaxAge` bound | **Gap**; `days` is bounded to 3650 and `limit` to 500 |
| `{{Special:RecentChanges}}` transclusion | **Gap** |
| ORES / quality filters | **Out of scope** |
| Thanks / rollback links | Rollback is **implemented**; Thanks is **out of scope** |

## 9. Watchlist and notifications

| Feature | Djanki status |
| --- | --- |
| Watch/unwatch from a page | **Implemented** |
| Watchlist page with change rows | **Implemented** (`days`, `limit`, hide minor/bots) |
| Watch-on-edit / watch-on-create preferences | **Implemented** |
| Email notification on watched change | **Partial**: opt-in `notify_watchlist` cron sweep with dedupe (ADR 0036), not instant Echo-style delivery |
| Raw watchlist edit / clear | **Gap** |
| Watchlist "changes since last visit" | **Gap** (recent changes has it) |
| Watchlist expiry | **Gap** |
| Watchlist feed / feed token | **Gap** |
| Watched-page remove controls | **Gap** (plain list only) |
| Per-row watchlist actions (patrol/rollback) | **Gap** |
| Echo / cross-wiki notifications | **Out of scope** |

## 10. Users and accounts

| Feature | Djanki status |
| --- | --- |
| Account creation | **Implemented**, gated by `SiteConfig.open_registration` and `no-create` blocks; **no CAPTCHA** and no username-policy/blacklist — **Gap** |
| Sign-in/out | Two session tiers, device list/revocation, one-time tokens, bot passwords — **Implemented** |
| Password change/reset | **Implemented** (rate-limited reset) |
| Email confirmation / email this user | **Implemented** |
| Preferences | Profile, language, timezone, signature, RC, watchlist, email, password, sessions, tokens — **Implemented**; appearance/skin, editing, search, gadgets and notification sections are **Gaps** |
| User page / talk page | Links and redirects — **Implemented**; user CSS/JS and subpages are **Gaps** |
| Contributions | Per-user/IP listing with namespace filter — **Implemented**; month/year, top-edit, tag, hide-minor and deleted-contribution filters are **Gaps** |
| User profile | Basic profile and groups/edit count — **Implemented** |
| User rename | **Gap** |
| 2FA | **Out of scope** |
| Central/global accounts | **Out of scope** |
| Thanks / Echo | **Out of scope** |
| Mass email / newsletters | **Out of scope** |
| OAuth provider / consumer registration | **Out of scope** (the API can validate OAuth2 bearer tokens through introspection; it is not an OAuth provider) |

## 11. User rights and groups

| Feature | Djanki status |
| --- | --- |
| Groups and bundled rights | **Implemented** (`GROUP_PERMISSIONS`, seeded on `post_migrate`) |
| Implicit groups, autoconfirmed promotion | **Implemented** (site-configurable thresholds) |
| User rights UI/API/MediaWiki action | **Implemented** with reason, expiry and grant history |
| Group expiry | **Implemented**; a cron/`sync_user_rights` job is tracked so expiry is exact rather than login-driven |
| `addgroups`/`removegroups`, self-change restriction | **Implemented** |
| Rights log | **Implemented** |
| Patrol/autopatrol | **Implemented** |
| `$wgRateLimits` / new-user action limits | **Gap** (DRF throttling covers API only) |
| Namespace-restricted rights (`$wgNamespaceProtection`) | **Gap** |
| Autopromote conditions beyond age/edit count | **Gap** |
| Friendlier permission/block/protect error pages | **Partial**: HTML messages exist but remain terse |
| Global groups / central auth | **Out of scope** |

## 12. Blocking

| Feature | Djanki status |
| --- | --- |
| Sitewide/partial blocks for users, IPs and CIDR ranges | **Implemented** |
| Expiry, reason, block log, `#id` lookup | **Implemented** |
| `nocreate`, `noemail`, `allowusertalk`, `hideuser`, soft IP blocks | **Implemented** |
| Partial action/page/namespace restrictions | **Implemented** for users; IP partial enforcement is method-level for anonymous requests |
| Autoblock | Last-used IP is **implemented**; subsequent-IP autoblock and cookie blocks are **Gaps** |
| Block list filters and unblock UI | **Implemented** |
| Block appeals / unblock requests | **Gap** |
| Global blocks, IP info, CheckUser | **Out of scope** |

## 13. Logs and moderation

| Feature | Djanki status |
| --- | --- |
| Unified operation log and API | **Implemented** |
| Dedicated logs | delete, block, rights, upload, move, patrol, protect — **Implemented**, with target/performer/day filters |
| Missing log types | new-users/account creation, rename, merge, import, tag administration and suppression logs are **Gaps** |
| Log search | Target/time/event filters — **Implemented** |
| Hidden log entries / per-entry suppression | **Partial** (visibility rules exist; no per-entry suppression) |
| AbuseFilter / SpamBlacklist | **Out of scope** |
| CheckUser | **Out of scope** |
| Nuke / mass delete | **Out of scope** |

## 14. Special pages

### Implemented equivalents

AllMessages, AllPages, ActiveUsers, Block, BlockList, BotPasswords, BrokenRedirects,
Categories, CategoryTree (extension-style), ChangePassword (preferences),
ChangeEmail (preferences), ConfirmEmail, Contributions, Diff (page view),
DoubleRedirects, EmailUser, FileDuplicateSearch, FileList, LinkSearch,
ListFiles, ListGroupRights, ListRedirects, ListUsers, Log, LonelyPages,
LongPages, MediaStatistics, MIMESearch, MostCategories, MostLinkedFiles,
MostLinkedPages, MostLinkedTemplates, MostRevisions, MovePage, MyContributions,
MyPage, MyTalk, NewFiles, NewPages, PageInfo, PasswordReset, PermanentLink,
Preferences, ProtectedPages, ProtectedTitles, Random, RecentChanges,
RecentChangesLinked, RelatedChanges, Search, ShortPages, SpecialPages,
Statistics, Tags, Unblock, UncategorizedFiles, UncategorizedPages,
UnusedCategories, UnusedFiles, UnusedImages, UnusedTemplates, Upload, UserLogin,
UserLogout, UserRights, Version, WantedCategories, WantedFiles, WantedPages,
WantedTemplates, Watchlist, WhatLinksHere.

### Present but incomplete

- **DeletePage, Protect, Undelete, RevisionDelete** — services and most API routes
  exist, but there is no browser page.
- **Upload** — works for new files; the browser cannot upload a new version.
- **MovePage** — rename and redirect; browser swap is not exposed.
- **Search** — no namespace filter or suggestions.
- **BlockList/Log** — filters exist; per-entry suppression and global views do not.

### Absent core special pages

AncientPages, ApiHelp, AutoblockList, BookSources, ComparePages, DeadendPages,
Export, FewestRevisions, Import, Interwiki, ListAdmins, ListBots, MergeHistory,
MostImages, MostInterwikis, MostLinkedCategories, NewSection, PagesWithProp,
PrefixIndex, Purge, RandomInCategory, RandomInNamespace, RandomRedirect, RunJobs,
TrackingCategories, UncategorizedCategories, UncategorizedImages,
UncategorizedTemplates, UnpatrolledPages, UploadStash, WithoutInterwiki.

### Out of scope

CentralAuth/global pages, CheckUser, AbuseFilter, Gadgets, TimedText, Lint,
MassMessage, Wikidata, Translate, and similar extension-provided pages.

## 15. Web UI, skin and localisation

| Area | Djanki status |
| --- | --- |
| Skins | One built-in responsive skin; no skin chooser or `skin` preference — **Gap** |
| Dark mode | System-following plus per-browser light/dark toggle — **Implemented** |
| Responsive layout | Sidebar drawer, card tables — **Implemented**; no separate mobile skin/domain — **Gap** |
| Printable view | Print CSS only; no printable route — **Partial** |
| Sidebar | Static partial; `MediaWiki:Sidebar` parsing — **Gap** |
| Common CSS/JS | `MediaWiki:Common.css`/`Common.js` injected — **Implemented** |
| Gadgets | **Gap** |
| User CSS/JS | **Gap** |
| RTL layout | No `dir` handling or RTL styles — **Gap** |
| Interface languages | English plus nine Chinese variants with script catalogues and render-time variant conversion — **Implemented** |
| Content interlanguage links | **Gap** |
| Plural overrides / per-message protection | **Gap** |
| `Special:` aliases | Only AllMessages, BotPasswords and Tags; other `/wiki/Special:*` titles are not aliased — **Gap** |
| `?action=` compatibility | Only `edit`, `history` and `watch`; `info`, `raw`, `delete`, `protect`, `purge` are 404s — **Gap** |

## 16. MediaWiki Action API compatibility

The `/api.php` adapter translates to the core services. It is deliberately a
subset, but the subset is narrower than a MediaWiki client expects.

**Implemented actions (16):** `query`, `parse`, `edit`, `move`, `delete`,
`undelete`, `protect`, `upload`, `watch`, `options`, `userrights`, `block`,
`unblock`, `patrol`, `maniptags` (Djanki-specific) and `rollback`.

**Query modules:** properties `info|categories|links|images|imageinfo|fileusage`
(no `revisions` continuation, no slots envelope); lists
`allpages|allimages|allusers|allcategories|search|recentchanges|prefixsearch|logevents|watchlist|usercontribs|blocks|tags`;
meta `siteinfo|userinfo` only.

**Absent modules:** actions `login`/`clientlogin`/`createaccount`/`logout`,
`compare`, `expandtemplates`, `purge`, `opensearch`, `revisiondelete`, `import`,
`mergehistory`, `filerevert`, `imagerotate`, `setpagelanguage`, `tag`,
`managetags`, `emailuser`, `feedwatchlist`, `feedcontributions`, `paraminfo`,
`help`; props `categoryinfo`, `contributors`, `deletedrevisions`,
`duplicatefiles`, `extlinks`, `linkshere`, `pageprops`, `redirectedfrom`,
`templates`, `transcludedin`, `coordinates`; lists `alllinks`, `allmessages`,
`allrevisions`, `backlinks`, `categorymembers`, `embeddedin`, `exturlusage`,
`filearchive`, `imageusage`, `logtypes`, `pageswithprop`, `protectedtitles`,
`random`, `trackingcategories`, `users`, `watchlistraw`; meta `allmessages`,
`filerepoinfo`, `tokens`.

**Generic parameter gaps:** `formatversion`, `maxlag`, `assert`/`assertuser`,
`uselang`, `variant`, `origin`, `curtimestamp`, `requestid`,
`errorformat`/`erroruselang`, `s-maxage`/`maxage`, `generator`, `titles=`,
`pageids=`, `revids=`, `redirects=`, `converttitles=`, `export`, and
`continue` composition across modules. Only `format=json` is accepted; XML,
PHP, JSONP, YAML, txt and raw formats are rejected.

**Write-action gaps:** no section/`appendtext`/`prependtext`/`createonly`/
`nocreate`/`md5`/`contentmodel`/`watchlist`/`basetimestamp`/`starttimestamp`/
captcha parameters on `edit`; `summary` is accepted but ignored (`comment` is
used); `baserevid` is mandatory where MediaWiki treats it as optional;
`token` is accepted but never validated; watched-page changes are not triggered
by edits; `action=delete`/`undelete`/`protect` are title-only; `action=query`
ignores `pageid`; `action=parse` accepts no `text`, `oldid`, `section`, `prop`
or `contentmodel`.

**Protocol gaps:** MediaWiki's `{"error":{"code","info","*"}}` envelope and
HTTP-200 error convention are not reproduced (Djanki returns its
`{"error":{"code","message","details"}}` envelope and real HTTP statuses); many
harmless MediaWiki parameters are rejected as unsupported rather than ignored.

**Response-shape gaps:** `rollback` uses `old_revid`/`new_revid` instead of
`revid`; `protect` returns a simplified protection list; `upload` returns no
`imageinfo`, `filekey` or warnings; `delete`/`undelete` return only
title/reason; `edit` omits `newtimestamp`, `watched` and `nochange`.

## 17. REST API

The first-party `/api/v1/` API is broader than the MediaWiki adapter and is
documented in [the API app docs](../apps/api/index.md). It covers pages,
revisions, slots, diffs, titles, namespaces, categories, files, tags,
operations, watchlists, users, rights, blocks, preferences, tokens, bot
credentials, paragraphs and merge proposals. Conventions differ from
MediaWiki by design (`base_revid` conflict detection, Djanki error envelope,
`PageNumberPagination`); trailing-slash conventions are inconsistent across
write endpoints.

## 18. Platform and deployment

| Capability | Djanki status |
| --- | --- |
| Transactional outbox and `relay_outbox` | **Implemented** for revision events; not a general job queue |
| Background job queue (`$wgJobQueue`) | **Gap**; work runs in request, commands or cron sweeps |
| Parser cache / page cache / object cache | **Gap**; every render parses and expands again |
| Interwiki map | **Gap** |
| External storage (S3/Swift) | **Gap**; local `MEDIA_ROOT` only |
| Server-side image scaling (thumbor/ImageMagick) | **Gap** |
| Search backend | Pluggable database and remote Rust service — **Implemented** |
| Parser/render service | Remote Rust service via `DJANKI_PARSER_SERVICE_URL` — **Implemented** |
| Session and credential security | Two-tier sessions, device projection, API/bot tokens, OAuth2 introspection — **Implemented** |
| CAPTCHA | **Gap** |
| AbuseFilter / spam blacklist | **Out of scope** |
| 2FA | **Out of scope** |
| OAuth provider | **Out of scope** |
| CentralAuth / global blocks / global groups | **Out of scope** |
| Echo notifications | **Out of scope** (email sweeps exist) |
| Gadgets / user scripts | **Out of scope** |
| VisualEditor / Parsoid | **Out of scope** |
| Wikidata / Translate / ContentTranslation | **Out of scope** |
| XML dumps / import / export | **Gap** |
| Web installer / update.php | **Out of scope** (Django management commands and migrations) |
| Multi-DC / load-balanced read tier | **Gap** (the Go read tier is a deferred future goal) |

## 19. Bundled extensions and skins

MediaWiki's official release tarball bundles a set of extensions that most wikis
enable. Djanki has no extension loader: anything not implemented natively is
absent. The list below follows recent 1.4x releases; exact bundle membership
varies by version.

| Bundled extension | Purpose | Djanki status |
| --- | --- | --- |
| CategoryTree | Category tree navigation | **Implemented natively** (`/special/category-tree/` and category pages) |
| Cite | `<ref>` and `<references/>` footnotes | **Gap** |
| CiteThisPage | Citation export for a page | **Gap** |
| CodeEditor | Syntax-highlighted editing of JS/CSS/JSON pages | **Gap** (those are not editable page models) |
| CodeMirror | Syntax highlighting in editors | **Gap** |
| ConfirmEdit | CAPTCHA on edits/registration | **Gap** |
| Gadgets | Site-defined gadget scripts/styles | **Gap** (out of scope) |
| ImageMap | `<imagemap>` clickable images | **Gap** (Djanki's "image map" is an internal filename→URL renderer map, not this extension) |
| InputBox | `<inputbox>` forms | **Gap** |
| Interwiki | Interwiki prefix table and `Special:Interwiki` | **Gap** |
| LocalisationUpdate | Fetch updated interface translations | **Gap / not applicable**: gettext catalogs are updated at deploy time |
| LoginNotify | New-device and failed-login alerts | **Partial**: new-device email is implemented; failed-login alerts are absent |
| Math | `<math>` rendering | **Gap** |
| MultimediaViewer | Media lightbox viewer | **Gap** |
| Nuke | Mass page deletion | **Gap** (out of scope) |
| OATHAuth | Two-factor authentication | **Gap** (out of scope) |
| PageImages | Page image extraction for previews/API | **Gap** |
| ParserFunctions | Parser function library | **Partial**: `#if`, `#ifeq`, `#switch`, `#expr`, `#ifexpr`, `#iferror`, `#ifexist`, `#titleparts`, `#time`; the string functions, `#rel2abs` and `#language` are missing |
| PdfHandler | PDF page rendering/thumbnails | **Gap** |
| Poem | `<poem>` formatting | **Gap** |
| Renameuser | Rename accounts | **Gap** |
| ReplaceText | Bulk text replacement | **Gap** |
| Scribunto | Lua modules | **Partial**: sandboxed Lua with a subset of `mw.*`; `mw.html` and most libraries are missing (ADR 0027) |
| SecureLinkFixer | Rewrite external links to HTTPS | **Gap** |
| SpamBlacklist | Spam URL blacklist | **Gap** (out of scope) |
| SyntaxHighlight_GeSHi | `<syntaxhighlight>` highlighting | **Gap** (Markdown code fences render without highlighting) |
| TemplateData | Template parameter documentation/editor | **Gap** |
| TextExtracts | Plain-text/HTML extracts API | **Partial**: search snippets only; no extracts API |
| Thanks | Thanks notifications | **Gap** (out of scope) |
| TimedMediaHandler | Audio/video playback and transcodes | **Gap** (out of scope) |
| TitleBlacklist | Title and username blacklist | **Gap** |
| VisualEditor | Visual editing | **Gap** (out of scope) |
| WikiEditor | Enhanced wikitext toolbar | **Partial**: Djanki has its own toolbar (bold/italic/link/code/heading/list/quote), preview and character count; template insertion, find/replace and highlighting are missing |

**Bundled skins:** Vector, MonoBook, Timeless and MinervaNeue (mobile). Djanki has
a single built-in responsive skin and no skin chooser — all four are **Gaps**.

## 20. Priorities

If the goal is MediaWiki-client and editor parity rather than a full clone:

1. **Browser moderation surface** — delete/undelete/protect/revision-delete,
   file version history and upload-new-version, file delete/protect.
2. **Action-API normalisation** — `formatversion`, `maxlag`, `assert`,
   `meta=tokens`, `generator`, `titles/pageids/revids`, multi-module composition,
   `continue` everywhere, MediaWiki error envelope, and the missing modules most
   clients call (`compare`, `opensearch`, `expandtemplates`, `purge`,
   `revisiondelete`, `import`/`export`).
3. **Parser/renderer depth** — references, `<nowiki>`/`<pre>`, heading anchors/TOC,
   galleries, `rowspan`/`colspan`, image options, a sanitized HTML channel
   (render-v2) and Rust parity.
4. **Search quality** — did-you-mean, operators, namespace filter, highlighting
   and a ranking profile.
5. **Media pipeline** — thumbnails/resizing, EXIF/dimensions, chunked upload,
   file revert/rotate, galleries and playback.
6. **Recent changes/watchlist finishing** — grouped view, live updates,
   bookmarks, `from`/`to`, raw watchlist, expiry and feeds.
7. **Remaining special pages and platform services** — the pages listed in §14,
   then job queue/parser cache if scale demands it.

This list is not a commitment to the current release. `docs/todo.md` remains the
authoritative record of active and deferred work.
