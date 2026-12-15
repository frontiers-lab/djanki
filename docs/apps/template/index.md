# Template App

`apps.template.services.transclusion.expand_templates()` provides bounded template
transclusion for the browser page renderer. Template names resolve in namespace 10;
positional/named arguments and `{{{name|default}}}` parameters are supported, and
defaults may reference other parameters (`{{{1|{{{2|fallback}}}}}}`).

Expansion is depth-limited, avoids cycles, and omits unresolved or unreadable
templates. HTML comments are stripped before expansion. Transcluded template text
honours `<noinclude>`, `<includeonly>` and `<onlyinclude>`; if any onlyinclude blocks
exist only their contents are transcluded. The source revision is never modified.

Extension tags are not expanded or consumed: a `<ref>`, `<references/>`,
`<syntaxhighlight>` or `<source>` element in a template reaches the renderer as
ordinary expanded text. The renderer therefore collects citations across the
page and every transcluded template in document order (ADR 0039); expansion does
not need a separate reference collector or placeholder stage.

## Lua modules

`Module:` (828) and `Module talk:` (829) are built-in namespaces. A module page stores
Lua source in its main slot and is invoked with:

```wikitext
{{#invoke:Module name|function|positional|name=value}}
```

`apps.template.services.lua.LuaModuleRuntime` embeds Lua through the optional `lupa`
dependency (`uv sync --extra lua`). One runtime is reused for all modules expanded on a
page. Modules see this documented subset of Scribunto:

- `frame.args` (positional keys are reachable as `frame.args[1]` and `frame.args["1"]`;
  missing keys return `""`)
- `frame:getParent()` and `frame:getTitle()`
- `frame:expandTemplate{title=..., args={...}}`
- `frame:callParserFunction{name=..., args={...}}` and
  `frame:callParserFunction(name, {args...})`
- `mw.text` (`trim`, `lower`, `upper`, `len`, `sub`, `ucfirst`, `lcfirst`, `split`)
- `mw.ustring` (`len`, `sub`, `lower`, `upper`; Unicode-aware)
- `mw.title.new` with `text`, `prefixedText`, `fullText`, `namespace`, `nsText`,
  `exists`, `id`, `isRedirect` and `getContent()`
- `mw.site.siteName`, `mw.site.stats` (`pages`, `articles`, `edits`, `files`,
  `users`), `mw.log` and `mw.logObject`
- `mw.language`: `getContentLanguage()`, `new(code)`/`getLanguage(code)`,
  `isRTL(code)`, `getDir(code)`, `formatNum(value, nocommafy)`,
  `plural(n, ...)` and `ucfirst`/`lcfirst`. Language objects expose the same
  operations as methods. The content language is `settings.LANGUAGE_CODE`;
  English uses `n == 1` for the first plural form, and `zh`-family languages use
  the first form for every count. `formatNum` only formats finite Lua numbers;
  strings and other values return unchanged, and values beyond the exponent,
  integer-size or output-length bounds fall back to their plain string form.

Module output is parsed as wikitext, so a module may return template calls.

The sandbox removes `io`, `os`, `package`, `debug`, `require`, `dofile`, `loadfile`,
`load`, `loadstring`, `collectgarbage`, `coroutine` and `arg`, caps memory at 64 MiB and aborts a
module after five million instructions. Any Lua or Python failure is logged and
renders empty text. Without `lupa`, `#invoke` also renders empty text and
`manage.py check` reports `template.W001`; install the extra to enable modules.

### Render budget

Every page expansion also has a wall-clock deadline shared by template
transclusion, parser functions and Lua module invocation. The UTF-8 setting
`DJANKI_TEMPLATE_CPU_SECONDS` (default `2.0`; `0` or less disables the wall-clock
cap) is read from the environment. A Lua debug hook calls a Python callback every
1000 instructions; the callback owns the instruction counter and deadline and
raises a dedicated exception, so module code cannot cancel the guard by
reassigning `error` or a deadline flag. `error`, `select`, `table.unpack`, `pcall`
and `xpcall` are captured before any module runs, and the `pcall`/`xpcall`
wrappers re-raise after a caught abort, so `while true do end` cannot hold a
request open even inside a module-defined `pcall` loop. Exceeding the wall-clock or
instruction budget logs a warning, renders the whole expansion as empty text, and
marks the page with `Pages with script errors`.

The expansion-count cap and the size cap are ordinary large-page limits, not
errors: they stop expanding further templates and keep the accumulated text plus
the raw remaining wikitext, without adding a tracking category.

`mw.site.stats` is computed once per page expansion with aggregate-only queries.
When tracking is computed while a revision is being written, the counts are a
best-effort snapshot that includes the transaction's own uncommitted rows; the
render path recomputes them independently.

`mw.html` is deliberately not exposed. The renderer escapes all non-generated
markup, and a raw-HTML channel requires a sanitizer, a render-v2 contract and Rust
parity; see ADR 0027.

### Tracking categories

`expand_templates_with_tracking()` returns a `TemplateExpansion` with the expanded
text and the tracking categories the expansion implies. `expand_templates()` is
the text-only wrapper. Template cycles and the nesting limit add
`Pages with template loops`; Lua errors, a missing `lupa` runtime and CPU or
instruction aborts add `Pages with script errors`. Expansion-count and size
exhaustion keep partial output and add no category.

The template app registers a properties enricher, so these keys are written to
`properties.tracking_categories` before each new revision is created. Client
input cannot set the key, and a main-text edit recomputes it, so a page that stops
erroring loses the tracking category on its next revision. The keys are merged
into the category projection as `CategoryBinding.is_tracking` rows and hidden from
ordinary category footers and `prop=categories` output; see
[ADR 0027](../../arch/decisions/0027-scribunto-libraries-and-tracking-categories.md).

Modules are trusted code: the sandbox bounds bugs rather than hostile editors, so
grant Module-namespace editing only to trusted users.

See [ADR 0025](../../arch/decisions/0025-template-modules-and-category-sort-keys.md).

## Template bindings

`TemplateBinding` is a rebuildable projection of each source page's transcluded
template **and module** pages. New revisions synchronize the bindings in the revision
transaction, using parse-v1 facts for wikitext and markdown-parser facts for Markdown,
plus a scan of `{{#invoke:...}}` targets; deleting a source page removes its bindings
and restoring resynchronizes them. The registered resolver uses the bindings to apply
active cascading protections through nested transclusions, up to ten source-page hops.
Deleted/suppressed sources and expired protections do not contribute. Rebuild or
inspect the projection with:

```bash
uv run python manage.py rebuild_template_bindings
uv run python manage.py rebuild_template_bindings --check
```

Core owns the projection and cascade-resolver registries. The template app registers
both from `AppConfig.ready()` to avoid a core-to-template import dependency.

```bash
uv run pytest apps/template/tests.py apps/parser/tests.py -q
```

## Parser functions and magic words

`expand_templates` evaluates common parser functions before falling back to page
transclusion:

- `#if`, `#ifeq`, `#switch`, `#expr` (numeric arithmetic), `#ifexist`
- `#ifexpr`, `#iferror`, `#titleparts`, `#time` (common single-letter format codes)
- `DEFAULTSORT` and `DISPLAYTITLE` expand to empty text; category sort keys come from
  the properties slot
- magic words `PAGENAME`, `FULLPAGENAME`, `NAMESPACE`, `BASEPAGENAME`,
  `SUBPAGENAME`, `SITENAME`, `NUMBEROFPAGES`, `NUMBEROFFILES`, `CURRENTYEAR`,
  `CURRENTMONTH`, `CURRENTMONTHNAME`, `CURRENTDAY`, `CURRENTTIME`, and `{{!}}` for a
  literal pipe.

Page-dependent magic words use the optional `context_title` argument; the web UI and
MediaWiki `action=parse` pass the page title. Unsupported functions expand to an
empty string.

## TemplateData

`apps.template.services.templatedata` implements the MediaWiki TemplateData
contract for Template-namespace pages (ADR 0052). The data lives in the page's
main slot as a `<templatedata>{ ... }</templatedata>` JSON block; there is no
separate model or migration, so it moves with the ordinary revision history.

The block is treated as inert metadata. `parse_templatedata()` reads and
validates it, `strip_templatedata()` removes it before rendering, transclusion,
template-binding extraction and tracking-category expansion, and the service
never passes the JSON to the template engine, Lua or parser functions. A JSON
description or default containing `{{...}}` therefore stays literal.

### Supported schema subset

- Top level: `description` (string), `params` (object), `paramOrder` (string
  list), `format` (`inline` or `block`), `maps` (object of mapping objects).
- Each parameter: `label`, `description`, `example` (strings), `type` (one of
  `unknown`, `string`, `line`, `number`, `boolean`, `date`, `url`,
  `wiki-page-name`, `wiki-file-name`, `wiki-user-name`, `wiki-template-name`,
  `content`, `unbalanced-wikitext`, `reference`, `external-id`), `required`
  (boolean), `default` (string, number or boolean), `aliases` (string list),
  `suggestedvalues` (strings or `{value, label?}` objects).
- `maps` entries accept `name` and `params`; each mapped column is a string or a
  string list.

Unknown top-level and per-parameter keys are preserved verbatim so data written
for a newer MediaWiki release survives an editor round trip. Malformed JSON,
unterminated blocks, non-object payloads and wrong field shapes raise
`InvalidTemplateData` (API code `invalid_templatedata`).

### Reading and writing

`set_templatedata(page_id=..., author=..., base_revid=..., data=...)` replaces
the first block in place (or appends one after a blank line) and then calls
`apps.core.services.pages.edit_page()`. The write is atomic and inherits the
mandatory `base_revid` conflict check, edit permission and protection, spam
blacklist, operation log and revision invariants. Text outside the JSON span is
preserved exactly. Only Template-namespace pages are accepted.

The browser editor lives at `/templatedata/{title}` and the API at
`/api/v1/templates/{lookup}/templatedata`. It edits `format`, `maps` (JSON) and
per-parameter `suggestedvalues` (one per line, or a JSON list for
`{value, label}` entries), and a parameter `default` keeps its chosen JSON type
(string/number/boolean) instead of being flattened to text. Template pages
render a read-only description and parameter table — including defaults such as
`0`/`false`, suggested values, format and maps — in the page body.

### Template insertion

The content editor's `{{T}}` toolbar button consumes the same API read path. A
small native `<dialog>` lets the editor type or pick a Template-namespace title,
then fetches `GET /api/v1/templates/{lookup}/templatedata` and renders one field
per documented parameter (label, type, required, default, aliases and
description) before building `{{Name|param=value|...}}`. Title suggestions come
from the opensearch endpoint filtered to namespace 10, and the last eight used
templates are remembered in `localStorage`. The feature is progressive: no
JavaScript leaves the ordinary textarea and POST form untouched, a missing block
or offline fetch keeps the dialog usable for a plain `{{Name}}` insertion, and a
browser without `showModal()` falls back to the original selection wrap. See
[ADR 0073](../../arch/decisions/0073-template-insertion-and-suggestion-recall.md).
