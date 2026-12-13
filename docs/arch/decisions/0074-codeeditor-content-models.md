# ADR 0074: CodeEditor-style CSS, JavaScript and JSON pages

- Status: Accepted
- Date: 2026-12-14
- Supersedes: none
- Related: ADR 0015 (content models), ADR 0022 (properties editor), ADR 0045 (Action API compatibility)

## Context

The content model has supported `css`, `js` and `json` values in
`ContentModel`, but the main slot was restricted to `markdown`, `wikitext` and
`text`. Interface CSS/JS pages such as `Djanki:Common.css` were therefore stored
as wikitext even though their content is code. Site administrators could not
create a page whose main slot is CSS, JavaScript or JSON, and the renderer would
have parsed code as prose if such a page existed.

MediaWiki's CodeEditor extension solves the same problem: it registers `css`,
`javascript` and `json` content models, exposes a plain source editor with
syntax highlighting, validates JSON, and renders code as escaped source rather
than wikitext. This ADR adopts that shape without adding an extension framework.

## Decision

### Main-slot content models

`MAIN_CONTENT_MODELS` is the supported set:

- `markdown` (default), `wikitext`, `text` — unchanged prose behaviour.
- `css`, `js`, `json` — code-like content.

CSS and JavaScript are stored verbatim. JSON is parsed on every write and stored
as canonical JSON text (sorted keys, compact separators) so the existing
content-addressing invariant `(content_model, sha1)` still yields identical
hashes for identical documents. The editor receives and posts JSON source as a
string; `canonicalize_main()` parses it, rejects invalid input with a clear
`ContentValidationError`, and only then hashes and stores it.

A page's main model is fixed at creation. `edit_page()` accepts an optional
`content_model` argument solely to reject a mismatch with a clear error; it
never changes the stored model. The browser editor does not offer a selector on
an existing page, and both the REST serializer and the service reject a posted
model that differs from the current one.

### Permissions

Selecting `css`, `js` or `json` at creation requires `core.edit_content_model`,
matching MediaWiki's `editcontentmodel` right. It is seeded to `interface-admin`.
Editing an existing code page is an ordinary edit and needs only `edit_page`
plus the object-level checks. In the `Djanki` (interface) namespace the existing
`core.edit_interface` gate still applies to all edits and creations.

`markdown`, `wikitext` and `text` remain freely selectable by any editor, so
existing clients and imports keep their behaviour.

### Rendering, never execution

`render_code_text()` in `apps.core.services.parser` is the dispatch point. For
`css`, `js` and `json` main slots it emits:

```html
<div class="code-view" data-content-model="css">
  <p class="code-view__model">CSS</p>
  <pre class="code-view__pre"><code class="language-css">…escaped source…</code></pre>
</div>
```

The source is HTML-escaped and is never expanded, parsed as wikitext, passed
through `render.html`, or converted for Chinese variants. The reading path, the
file-description path and the preview endpoint all use this helper.

The trusted injection path for `Djanki:Common.css` and `Djanki:Common.js` is
unchanged: `site_asset()` reads the stored text of the language-neutral page and
the base template injects it as a `<style>`/`<script>` block. This is an
interface-admin-only path and deliberately does not use the escaped renderer.

### Search

Code pages remain searchable by title but do not contribute their source to
full-text search or snippets. `sync_search_document()` stores the title as
`searchable_text`, an empty `snippet_text`, and no body, so source identifiers
and punctuation do not pollute prose results. `rebuild_search_index --check`
uses the same rule.

Projections also skip code: link and template bindings do not parse CSS/JS as
Markdown or wikitext, and tracking-category expansion receives empty text for
code slots.

### Editing UI

The existing textarea, syntax overlay and save path are reused. The editor
templates show a model badge, set `data-editor-language` to the model, hide
Markdown formatting tools and help for code models, and display a content-model
select only when creating a page. A missing page can be opened with
`/edit/{title}?model=css` (the `/new/` form redirects this way). Invalid JSON
round-trips through the bound form unchanged so the author does not lose
formatting while correcting it; a successful save stores canonical JSON.

There is no JavaScript-only editor and no new dependency. Highlighting remains
the existing cheap overlay, which is best-effort and does not execute source.

### API and MediaWiki

REST creation accepts `content_model` from `MAIN_CONTENT_MODELS` and validates
JSON server-side. REST editing accepts the field only to reject a change.
`prop=revisions` reports `contentmodel` in both formatversion 1 and 2.

`action=edit` intentionally keeps its existing restriction: it creates
`wikitext` pages and edits only wikitext pages. This divergence is documented
rather than widened, because the MediaWiki adapter is a compatibility surface
for tools that expect wikitext, and code pages have a dedicated browser/REST
path. A client that needs to write CSS/JS/JSON uses the REST API.

### Compatibility notes

- `Text` pages continue to render through the wikitext renderer, preserving the
  pre-existing behaviour.
- `ContentModel` values did not change, so no migration is needed.
- The XML importer still accepts only `wikitext`, `markdown` and `text`.

## Consequences

- Interface CSS/JS can be stored with the correct model and still be injected
  by the trusted site-asset path.
- Code pages cannot silently change model through an ordinary edit; a deliberate
  migration would need a future change-model service.
- JSON round-trips change whitespace because storage is canonical. This is
  required by the content-addressed model and is visible only in the stored
  revision, not in the failed-edit form.
- Editors who need code models need `core.edit_content_model`; the seeded
  `interface-admin` group already has it.
