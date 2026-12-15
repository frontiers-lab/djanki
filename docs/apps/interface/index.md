# Interface App

`apps/interface` makes interface text a wiki-editable facet of the site. The
design is recorded in [ADR 0019](../../arch/decisions/0019-mediawiki-namespace-interface-messages.md):
pages in the `Djanki` namespace (namespace 8) override message keys, with
`Djanki:<key>/<language>` subpages for a single language and `Djanki:<key>` for
the site default. The legacy `MediaWiki:` prefix is accepted as a compatibility
alias and canonicalizes to `Djanki:`; storage still keys on namespace ID 8, so
imported pages need no migration (ADR 0055).

## Resolution

`{% ui "key" %}` (and the Python `ui(key, **params)` helper) resolves:

1. the exact language page, then its base language and configured variants;
2. the language-neutral site page;
3. the explicit default or the generated registry default;
4. the key itself;
5. Django gettext for that English default.

Existing `{% translate "..." %}` tags were converted one-for-one. The key is the
English source string, which is also the gettext msgid, so the shipped
`locale/zh_Hans` and generated `locale/zh_Hant` catalogues keep working without
regeneration. Regional Chinese codes (`zh-tw`, `zh-hk`, ...) resolve interface text
through the shared script catalogue; the content variant is managed separately by
`common.zh_variant`. Dotted stable keys with an explicit default are supported for
new code:

```django
{% ui "page.edit" "Edit" %}
{% ui "revision.label" "Revision %(rev)s" rev=revision.pk %}
```

Parameters accept `%(name)s` and MediaWiki-style `$1`/`$name`; HTML escaping is
applied by the template tag. `apps/interface/contracts/messages.json` is the
generated catalogue used by `Special:AllMessages` and by a CI freshness check.

## Models

| Model | Purpose |
| --- | --- |
| `InterfaceMessage` | Rebuildable `(key, language) -> text` projection with `page` and `source_revision` |

The page revision remains the source of truth. `sync_interface_messages` runs
inside the core revision transaction through the projection registry; delete
releases the rows and restore re-syncs them. A suppressed current revision is not
projected, and changing its suppression resynchronizes the rows immediately, so a
suppressed `Common.js` stops being injected. Rebuild with:

```bash
uv run python manage.py rebuild_interface_messages --check
uv run python manage.py rebuild_interface_messages
```

The same operation is exposed as the `rebuild-interface-messages` maintenance
action under `/special/maintenance/`.

## Permissions

Namespace-8 pages are code-like content. `core.edit_interface` is required in
addition to `core.edit_page`/`core.move_page`/`core.delete_page` for pages in the
namespace; `create_page` checks it before creating a row. The `interface-admin`
group carries `core.read`, `core.edit_page`, `core.move_page`,
`core.edit_interface` and `core.edit_content_model`.

## Site assets

`Djanki:Common.css` and `Djanki:Common.js` are exposed by
`context_processors.interface_assets` and injected by `webui/base.html` as a
`<style>` block in the head and a `<script>` block at the end of the body. They
are trusted interface-admin content, language-neutral and not escaped. Only the
site-default `Djanki:<key>` page is consulted; a `<key>/<language>` subpage
never changes a site asset. A page stored under the legacy `MediaWiki:` alias is
still injected because the projection keys on namespace 8. Shared key names live
in `apps/interface/constants.py` so the projection, context processor and
`Special:AllMessages` cannot drift.

## Sidebar

`Djanki:Sidebar` is the site navigation page (ADR 0076). It is ordinary
namespace-8 content: history, diffs, watchlists, protection and `core.edit_interface`
apply, but the text is parsed as a navigation grammar instead of rendered as a
message.

```
* Section
** Label|Target
** Label|Target|Icon
```

- `* Section` starts a group.
- `** Label|Target` adds a link. A target is an internal page title, alias or
  redirect; an absolute `http`/`https` URL; a single-slash site-relative URL; or
  a known `Special:` page such as `Special:RecentChanges`, `Special:Search` or
  `Special:NewPages`.
- The optional third field selects an inline sprite icon from `webui/_icons.html`.
- Blank lines and `#` comments are ignored; `<!-- ... -->` comments are stripped.
- A link before the first heading starts an implicit heading-less group.

Individual malformed lines are skipped. The whole page is rejected when it
exceeds 20,000 characters, 400 lines, 12 groups, 20 links per group or 80 links
total. Internal titles run through `resolve_title()`, so aliases and redirects
resolve to the canonical page and missing titles are dropped. Unknown
`Special:` names are dropped, and only `http`/`https` or single-slash relative
URLs are accepted, so `javascript:`, `data:`, `mailto:` and protocol-relative
links cannot be injected. Labels and URLs are autoescaped by the template.

`apps.interface.services.sidebar.active_sidebar_navigation(request)` is exposed
by the context processor as `sidebar_nav`. It returns `None` when the page is
absent, empty, deleted, suppressed, redirected or invalid, and
`webui/_site_nav.html` renders the built-in static groups instead. A valid page
replaces only the groups; the desktop sidebar, the responsive drawer and the
`site-nav__*` / `nav-drawer` containers stay as they are. The current page is
marked with `aria-current="page"` by comparing the request's resolved title, or
the normalized path for URL and `Special:` links.

Interface administrators also get an "Edit sidebar" link to
`/edit/Djanki:Sidebar` in the navigation, and `Special:AllMessages` documents the
syntax and links to the same editor. `sidebar_status()` reports the honest state
(absent/empty/invalid/no resolvable links/active) with parse errors, so a broken
page is never reported as supplying the navigation while the fallback renders.
`Djanki:Common.json` is not a site asset: nothing consumes it, so it is not
listed among the injected `Common.css`/`Common.js` assets.

## Gadgets

A gadget is a page `Djanki:Gadget-<name>` whose main slot is JSON:

```json
{
  "title": "Wikitext highlighter",
  "description": "Adds syntax highlighting to the editor.",
  "scripts": ["Djanki:Gadget-highlighter.js"],
  "styles": ["Djanki:Gadget-highlighter.css"],
  "default": true,
  "targets": ["desktop"]
}
```

`title` is required; `description` defaults to empty; `scripts`/`styles`
default to empty and at least one is required; `default` defaults to `false`;
`targets` defaults to `["desktop"]` and accepts `desktop`/`mobile`. Every
referenced page must be a live, non-suppressed, non-redirect namespace-8 page.
References may use the canonical `Djanki:` prefix or the legacy `MediaWiki:`
alias because resolution keys on namespace ID 8. An invalid definition is
reported but never injected.

`apps/interface/services/gadgets.py` parses and validates definitions, caches
the result under a generation counter, and exposes the concatenated payloads.
The interface projection bumps that generation on every namespace-8 revision
(create, edit, delete, restore, suppress), so a gadget or asset edit is visible
immediately in the writing process. A 60-second TTL is only a cross-process
backstop.

Selection is per user. `default: true` gadgets apply to a reader without a
preference row; a saved Preferences "Gadgets" list is the complete enabled set,
so a default can also be switched off. Anonymous readers receive the defaults.
`UserPreferences.gadgets` is JSON (`null` means "use defaults"), added by user
migration 0021.

`context_processors.interface_assets` injects `gadget_css` and `gadget_js`
after `Common.css` and `Common.js` in `webui/base.html`. Like the common assets,
they are trusted interface-administrator content and are not escaped. A reader
without JavaScript still receives the ordinary server-rendered page; gadget
scripts simply do not run.

## Surfaces

- `GET /special/all-messages/` — searchable key catalogue with defaults, current
  overrides, edit/create links, the site-asset section and the sidebar syntax
  guide.

  overrides, edit/create links, and the site-asset section.
- `GET /special/gadgets/` — list and validate gadget definitions for
  `core.edit_interface` holders, including parse and missing-asset errors.
- `{% ui %}` — template tag in `apps.interface.templatetags.interface_tags`.
- `ui`, `ui_lazy`, `resolve_interface_text`, `site_asset` — Python services.
  `ui_lazy` is used for form labels so the language is resolved at render time.
- `interface.text` — filter hook run after resolution.
- `active_sidebar_navigation`, `build_sidebar_navigation`, `parse_sidebar` —
  editable sidebar resolution and parsing.

Search excludes namespace 8, both when indexing and when querying, so
configuration does not appear as article content.

## Caching

`overrides_for(language)` loads the language chain in one query and caches the
result in the process-wide Django cache. A write bumps a generation counter, so
the same worker sees the change immediately; other workers see it at latest
after the 60-second TTL. `clear_interface_cache()` jumps to a fresh generation
(used by tests and maintenance).

The parsed sidebar is cached under
`djanki.interface.sidebar.v1.<generation>`, using the same generation counter, so
any namespace-8 write invalidates it. The
60-second TTL bounds stale target URLs after a page move; active state is applied
per request after the cache read.

## Non-goals / limitations

- No plural or grammatical-gender override syntax yet; the five plural
  `{% blocktranslate %}` strings remain gettext-only.
- No per-message protection defaults or gadget registry.
- The sidebar is language-neutral; `Djanki:Sidebar/<language>` is ignored.

- No `Djanki:Sidebar` or per-message protection defaults. Gadget definitions
  are discovered from page-title prefixes rather than a separate registry page;
  `targets` has only `desktop`/`mobile` buckets and no per-skin mapping.
- Interface pages are not content: they are excluded from search, not from
  recent changes or watchlists (MediaWiki also shows interface edits there).
