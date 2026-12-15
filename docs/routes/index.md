# Routes

## Implemented routes

See [API app](../apps/api/index.md) for request/response details.

| Method | Path |
| --- | --- |
| GET/POST | `/api/v1/pages/` |
| GET/POST | `/api/v1/tokens/` |
| DELETE | `/api/v1/tokens/{id}/` |
| POST | `/api/v1/tokens/{id}/rotate/` |
| GET | `/api/v1/operations/` |
| GET | `/api/v1/search/?q=...` |
| POST | `/api/v1/bot-credentials/` |
| DELETE | `/api/v1/bot-credentials/{uuid}/` |
| POST | `/api/v1/files/` |
| GET | `/api/v1/files/{id}/` |
| GET | `/api/v1/files/{id}/revisions/` |
| POST | `/api/v1/files/{id}/move` |
| GET | `/api/v1/recent-changes/` |
| GET/DELETE | `/api/v1/pages/{id}/` |
| POST | `/api/v1/pages/{id}/edit` |
| GET | `/api/v1/pages/{id}/revisions/` |
| POST | `/api/v1/pages/{id}/restore` |
| POST | `/api/v1/pages/{id}/move` |
| POST | `/api/v1/pages/{id}/protect` |
| POST/DELETE | `/api/v1/pages/{id}/watch` |
| GET | `/api/v1/watchlist/` |
| GET | `/api/v1/revisions/{revid-or-slug}/` |
| GET | `/api/v1/revisions/{revid-or-slug}/slots/` |
| GET | `/api/v1/titles/?title=...&namespace=0` |
| GET | `/api/v1/titles/bindings/?title=...` |
| GET | `/api/v1/categories/` |
| GET | `/api/v1/categories/members/?title=...&namespace=14` |
| GET | `/api/v1/categories/bindings/?title=...&namespace=14` |
| GET | `/api/v1/users/{id}/` |
| POST | `/api/v1/users/{id}/block` |
| POST | `/api/v1/users/{id}/unblock` |
| GET | `/api/v1/users/{id}/blocks/` |
| GET/POST | `/api/v1/users/{id}/rights/` |
| GET/PATCH | `/api/v1/users/me/preferences/` |
| GET | `/api/v1/users/{id}/contributions/` |
| GET | `/api/v1/groups/` |
| POST | `/api/v1/revisions/{lookup}/patrol` |
| POST | `/api/v1/blocks/` |
| POST | `/api/v1/blocks/lift` |
| POST | `/api/v1/blocks/{id}/lift/` |
| GET | `/api/v1/blocks/ip/?ip=...` |
| GET | `/api/v1/revisions/{revid-or-slug}/diff/?against=...` |
| GET | `/api/v1/pages/{id}/paragraphs/?revid=...` |
| POST | `/api/v1/pages/{id}/paragraphs/lock/` |
| DELETE | `/api/v1/pages/{id}/paragraphs/lock/{index}/` |
| POST | `/api/v1/pages/{id}/edit-paragraphs/` |
| GET | `/api/v1/pages/{id}/merge-proposals/?status=...` |
| GET | `/api/v1/pages/{id}/merge-proposals/{pid}/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/decide/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/apply/` |
| POST | `/api/v1/pages/{id}/merge-proposals/{pid}/withdraw/` |
| GET | `/api/v1/namespaces/` |
| POST | `/internal/v1/parse` (shared internal token) |
| GET | `/internal/v1/search` (shared internal token) |
| GET/POST | `/api.php` |
| GET | `/` (redirects to the main page named by `MediaWiki:Mainpage`) |
| GET/POST | `/login/` |
| POST | `/logout/` |
| GET/POST | `/register/` |
| GET/POST | `/preferences/` (`?section=profile|recent-changes|watchlist|email|password|sessions|tokens`) |
| GET/POST | `/password-reset/` |
| GET/POST | `/password-reset/{uidb64}/{token}/` |
| GET | `/confirm-email/{token}` |
| GET | `/contributions/{username}` |
| GET | `/user/{name}` |
| GET | `/user/{name}/talk` |
| GET/POST | `/user/{name}/email` |
| POST | `/i18n/setlang/` (language preference endpoint) |
| GET | `/wiki/{title}` (`?oldid=`, `?diff=prev&oldid=`, `?diff=N&oldid=M`) |
| GET | `/wiki/File:{name}` (file description page) |
| GET | `/wiki/Special:AllMessages` (redirects to the message catalogue) |
| GET | `/history/{title}` |
| GET/POST | `/wiki/{title}?action=edit\|history\|watch` (MediaWiki compatibility) |
| GET | `/new/` (title prompt; redirects to `/edit/{title}` or the page) |
| GET/POST | `/edit/{title}` (content only; creates when missing) |
| POST | `/edit/{title}/preview` (renders editor text, writes nothing) |
| GET/POST | `/properties/{title}` (aliases, categories, infobox rows) |
| GET/POST | `/move/{title}` (rename/swap with optional redirect) |
| POST | `/watch/{title}` |
| GET | `/paragraphs/{title}` |
| POST | `/paragraphs/{title}/lock` |
| POST | `/paragraphs/{title}/edit` |
| POST | `/paragraphs/{title}/proposals/{id}/decide` |
| POST | `/paragraphs/{title}/proposals/{id}/apply` |
| POST | `/paragraphs/{title}/proposals/{id}/withdraw` |
| GET | `/r/{revid-or-slug}` |
| GET | `/recent-changes/?days=&limit=&namespace=&user=&hideminor=&hidebots=&hideanons=&hideliu=&hidemyself=&hidepatrolled=&since=last` |
| GET | `/recent-changes/feed/` |
| POST | `/patrol/{revision_id}` (`patrolled=false` unpatrols) |
| POST | `/rollback/{title}` |
| GET | `/watchlist/` |
| GET | `/watchlist/pages/` |
| GET/POST | `/upload/` |
| GET | `/wiki/Category:{name}` |
| GET | `/search/?q=...&namespace=` (repeated `namespace` for multi-namespace search) |
| GET | `/opensearch.xml` (OpenSearch description document) |
| GET | `/special/` |
| GET | `/special/<slug>/` |
| GET | `/special/random/` |
| GET | `/special/page-info/?title=...` |
| GET | `/special/category-tree/` |
| GET | `/special/statistics/` |
| GET | `/special/version/` |
| GET | `/special/namespaces/` |
| GET | `/special/all-messages/?q=...&lang=...` (interface catalogue, language switch) |
| GET | `/special/maintenance/` |
| POST | `/special/maintenance/<slug>/` |
| GET/POST | `/special/user-rights/` |
| GET | `/special/group-rights/` |
| GET/POST | `/special/block/` |
| GET/POST | `/special/unblock/` |
| GET/POST | `/special/bot-passwords/` (alias `/wiki/Special:BotPasswords`) |
| GET/POST | `/special/tags/` (alias `/wiki/Special:Tags`) |
| GET/POST | `/api/v1/tags/` |
| PATCH | `/api/v1/tags/{name}/` |
| GET | `/api/v1/tags/{name}/revisions/` |
| GET | `/special/protection-log/?page=...&action=...&level=...&expiry=...&performer=...` |
| POST | `/api/v1/pages/{id}/rollback` |
| GET | `/special/log/<log_type>/?target=...&performer=...&days=...` (`delete`, `block`, `rights`, `upload`, `move`, `patrol`) |
| GET | `/api/schema/`, `/api/docs/` |
| GET/POST | `/delete/{title}` (browser deletion, CSRF, `base_revid`) |
| GET/POST | `/undelete/{title}` (browser restore of a soft-deleted page) |
| GET/POST | `/protect/{title}` (edit/move/create protection with expiry) |
| POST | `/suppress/{revision_id}` (toggle revision visibility) |
| GET | `/special/deleted-pages/` |
| GET/POST | `/special/nuke/` (prefix preview and mass deletion) |
| GET/POST | `/special/rename-user/` |
| GET/POST | `/special/interwiki/` (alias `/wiki/Special:Interwiki`) |
| GET | `/special/cite-this-page/?page=...&id=...` |
| GET | `/special/export/` (MediaWiki XML export) |
| GET/POST | `/special/import/` (restricted MediaWiki XML import) |
| GET/POST | `/templatedata/{title}` (TemplateData viewer/editor) |
| GET/POST | `/watchlist/raw/` (bulk watchlist editor) |
| POST | `/watchlist/` with `action=clear` |
| GET | `/recent-changes/?group=page&live=1` (grouped view and live polling) |
| GET | `/recent-changes/updates/?since=...` (JSON update feed) |
| GET/POST | `/api/v1/search/` with `namespace=`, `/api/v1/search/suggestions/`, `/api/v1/search/opensearch/` |
| POST | `/api/v1/revisions/{lookup}/suppress` |
| POST | `/api/v1/pages/nuke/` |
| POST | `/api/v1/users/{id}/rename` |
| GET/PUT/POST | `/api/v1/templates/{lookup}/templatedata` |
| GET | `/api/v1/files/{id}/revisions/{revision_id}/download` |
| GET/POST | `/special/merge-history/`, `/special/compare-pages/`, `/special/expand-templates/`, `/special/purge/`, `/special/api-help/` (ADR 0058) |
| GET/POST | `/special/site-config/` (site switches + DB blacklists, `core.manage_site_config`, ADR 0078) |
| GET/POST | `/special/account-admin/` (create/delete accounts, revoke others' tokens/bot credentials/sessions) |
| GET/POST | `/special/redirects/` (manual redirects; `?redirect=no` on `/wiki/{title}` and `/edit/{title}` shows/edits the source) |
| GET/POST | `/slots/{title}` (all revision slots; add/edit/remove additional slots) |
| GET | `/special/binding-history/?kind=title|category&q=...` (incl. released bindings) |
| GET | `/special/tag-audit/?tag=...&user=...` |
| POST | `/revision/{id}/tags`, `/revision/{id}/deleted`, `/suppress-page/{page_id}` |
| GET/POST | `/special/abuse-filter/`, `/special/abuse-filter/log/` (ADR 0062) |
| GET | `/special/checkuser/` (superuser only, ADR 0063) |
| GET/POST | `/notifications/` (`?type=` filter; POST `action=open` marks read and redirects), `/watchlist/feed/<token>/`, `/recent-changes/feed/atom/` |
| POST | `/thanks/{revision_id}`, `/api/v1/revisions/{lookup}/thanks`, `action=thank` |
| GET/POST | `/special/replace-text/`, `/special/gadgets/`, `/templatedata/{title}` |

`{revid-or-slug}` accepts a decimal global revid or `p{page_id}-r{page_rev_number}`.

## Web UI

The server-rendered UI covers page rendering, canonical redirects, main-slot editing,
revision history, revision permalinks and diffs, recent changes (flat, grouped by page,
and live-polling), browser search with namespace filters, highlighting and suggestions,
a home page, sign-in, sign-out and self-service registration, category and
file-description pages with version history and upload-new-version, watchlist, upload,
browser moderation (delete/restore/protect/revision suppression), Nuke, account rename,
interwiki administration, TemplateData, CiteThisPage, and XML export/import. Wikitext
and Markdown render through the render-v1/markdown-v1 contracts, including linked-image
`<img>` rendering, thumbnails, Cite footnotes and SyntaxHighlight blocks, and the
MediaWiki compatibility routes above mirror the same actions.
Paragraph locks, paragraph edits and merge-proposal review are available at
`/paragraphs/{title}` (ADR 0013), with the REST API remaining the programmatic surface.

`/` redirects to the wiki's main page named by `MediaWiki:Mainpage` (default
`Main Page`), so the home is an ordinary document with a history and edit actions.
The complete page list lives at `/special/all-pages/`.

Every route renders a whole document. A request carrying `X-Djanki-Fragment: 1`
receives the same page template with a fragment base, so `djanki.js` can swap the
content region during History API navigation (ADR 0017). No route is fragment-only,
and nothing requires JavaScript.

The interface is translated through Django's `gettext` catalogs (`en`, `zh-hans`,
`zh-hant`). Regional Chinese codes (`zh-cn`, `zh-tw`, ...) activate a script catalog
while keeping the regional code for render-time content conversion.
`/i18n/setlang/` is reached by the footer language switch, the sign-in card and the
language field in Preferences; the preference is stored on `UserPreferences.language`
and the footer switch sets the session/cookie for anonymous readers. Design tokens,
component rationale and breakpoints are documented in
[the web UI design](../apps/webui/design/index.md).
