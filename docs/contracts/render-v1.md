# Wikitext Renderer Contract v1

Status: current. Contract name `wikitext-renderer`, version `1`.

The parser boundary exposes two contracts: [parse-v1](parse-v1.md) for structured
facts and this one for escaped HTML. Both are part of the replaceable parser
component (ADR 0014); an implementation may satisfy them separately or together.

## Request

```json
{"wikitext": "== History ==\nSee [[Foo|the foo]]."}
```

The HTML link prefix is part of the call (`link_prefix`, default `/wiki/`), not the
document. Templates are expanded before rendering by the caller; the renderer never
evaluates them.

The call may also carry an optional `interwiki` object mapping a case-folded
prefix to an absolute `http`/`https` URL template containing `$1`:

```json
{"wikitext": "See [[w:Main Page|Wikipedia]].", "interwiki": {"w": "https://en.wikipedia.org/wiki/$1"}}
```

Absence of `interwiki` (or an empty object) means no interwiki resolution. The
object is additive and does not change any existing output.

## Response

Escaped HTML as a string:

```html
<h2>History</h2>
<p>See <a href="/wiki/Foo">the foo</a>.</p>
```

### Tag and escaping rules fixed by v1

- The renderer generates only `p`, `h1`–`h6`, `ul`, `ol`, `li`, `a`, `strong`,
  `em`, `table`, `tr`, `th`, `td`, `caption`, `dl`, `dt`, `dd`, `img`, `figure`,
  `figcaption`, `sup`, `span`, `pre` and `code`. Every other character from the
  source is HTML-escaped; raw HTML is never passed through, including inside link
  captions and headings.
- `== heading ==` through `====== heading ======` become `h2`–`h6`; a leading or
  trailing space is trimmed. `= heading =` becomes `h1`.
- Blocks are separated by blank lines and wrapped in `p`. A single newline inside a
  block stays a newline inside one paragraph.
- Consecutive lines starting with `*` form a `ul`; lines starting with `#` form an
  `ol`. Extra markers nest: `**` nests a `ul` inside the previous item, `#*` nests a
  `ul` under an ordered item, and so on; the last marker decides the nested type.
- `[[Target]]` becomes `<a href="{link_prefix}{target}">Target</a>`;
  `[[Target|caption]]` uses the caption. Spaces become underscores in the href;
  a `#fragment` is dropped from the href and, without a caption, from the label.
- With an `interwiki` map, a case-insensitive prefix match in
  `[[prefix:Target]]` or `[[prefix:Target|caption]]` becomes
  `<a class="external" rel="nofollow" href="...">`. The target is URL-quoted into
  `$1`, spaces become underscores, `/` stays a path separator and a `#fragment`
  is preserved. Without a caption the label is the full target including the
  prefix. Unknown prefixes, an empty target after the prefix and a leading colon
  (`[[:w:Foo]]`) keep the internal-link, category and file rules above.
- `[[Category:...]]` links are hidden from the rendered body; a paragraph that
  contains only categories is omitted.
- `[[File:...]]` and `[[Image:...]]` normally become `<a class="file" href="...">`
  links to the File-namespace title, labelled with the file name; parameters such
  as `thumb` and captions are ignored in v1. When the caller supplies an image map
  (`{"Photo.jpg": "/api/v1/files/1/"}`), a mapped file renders as
  `<img src="{url}" alt="{filename or caption}">`. A `thumb`/`thumbnail`
  parameter wraps it in `<figure>` with an optional `<figcaption>`, and a numeric
  `NNpx` parameter becomes a `width` attribute.
- `[https://url label]` becomes `<a href="url" rel="nofollow">label</a>`; without a
  label the URL is the label. Only `http` and `https` URLs are linked; any other
  bracketed text stays escaped plain text.
- Consecutive `;`/`:` lines form a `dl`; `; term : definition` splits into
  `dt`/`dd`, and a `:` line alone becomes `dd`.
- `'''text'''` becomes `strong`; `''text''` becomes `em`, including inside link
  captions.
- `{| ... |}` becomes a `table`. `|-` starts a row, `!` cells (split by `!!`)
  become `th`, `|` cells (split by `||`) become `td`, and `|+` becomes a
  `caption`. `class`/`id` attributes on the table and `class` on cells are
  preserved; other attributes are ignored. Tables nest inside cells. Inline markup
  renders inside cells.

### Cite (`<ref>` and `<references/>`)

Cite is pre-processed into opaque tokens before block rendering, so reference
text never becomes block structure and cannot inject raw HTML. Templates are
expanded before rendering, so references defined in transcluded templates are
collected together with the page's own references, in document order.

- `<ref>text</ref>` and `<ref name="x">text</ref>` render
  `<sup class="reference"><a href="#cite_note-N">[N]</a></sup>`, where `N` is the
  footnote's 1-based position in document order.
- `<ref name="x" />` reuses the number of the first definition of `x`. A later
  definition with the same name is ignored; if the first definition was empty, a
  later non-empty definition fills it. A self-closing reference whose name was
  never defined still gets its own empty footnote, so numbering is deterministic.
  Names are compared exactly (case-sensitive) after trimming whitespace.
- Footnote text is rendered with the normal inline rules (links, emphasis) and is
  always escaped.
- `<references/>` renders the numbered
  `<ol class="references"><li id="cite_note-N"><span class="reference-text">…</span></li>…</ol>`
  at that position. `<references>…</references>` is accepted as a marker and its
  body is ignored. The complete list is emitted at every marker.
- A reference page with no marker gets a trailing `<h2>References</h2>` and the
  same list appended at the end. MediaWiki reports an error instead; Djanki keeps
  the references visible. This is a deliberate v1 choice.
- Reference tags inside `<syntaxhighlight>`/`<source>` code are not collected.
  `group` and other attributes are accepted and ignored (all footnotes share one
  list).

### SyntaxHighlight (`<syntaxhighlight>` and `<source>`)

- `<syntaxhighlight lang="python">code</syntaxhighlight>` renders
  `<pre class="mw-highlight"><code class="language-python">escaped code</code></pre>`;
  `<source>` is an alias with identical output.
- Only `lang`/`language` is used. A language is accepted only when it matches
  `[A-Za-z0-9_+.-]+`; otherwise the `language-*` class is omitted. Other
  attributes are ignored.
- Code content is always escaped and is never interpreted as wikitext, links or
  references.
- An element on its own line becomes a block. An element embedded inside a
  paragraph has its `pre` substituted in place, which is invalid nesting; authors
  should put `<syntaxhighlight>`/`<source>` on their own line. The same applies to
  an inline `<references/>` marker.
- v1 performs no tokenization: no Pygments or other highlighter is used, so the
  Python and Rust implementations return byte-identical HTML. Token colouring is
  additive future work under a new contract version.

### Not fixed by v1

Non-class/id table attributes, non-numeric image sizing, section transclusion and
Scribunto/Lua semantics are not rendered. Each is additive work under
the same tag/escaping rules and requires new conformance cases or a new version.

## Chinese variant conversion (adapter step)

Render-v1 is language-neutral and its output is unchanged. Chinese variant
conversion is a caller-side adapter step around the renderer, not part of this
contract:

- the caller applies `common.zh_variant.convert_markup()` to expanded source
  before calling the renderer, resolving MediaWiki `-{...}-` rules and visible
  text;
- after the renderer returns HTML (and after the `render.html` filter), the
  caller applies `common.zh_variant.convert_html()`, which converts text nodes
  only and leaves tags, attributes, entities and whitespace byte-for-byte
  identical;
- link `href` values, image `src`/`alt`, template names and code regions are
  never converted.

A renderer implementation therefore never receives a variant parameter and must
not vary its output by language. The Rust service in `services/parser` and its
`render-v1.json` conformance cases remain unchanged.

## Service endpoint

The Rust service in `services/parser` implements this contract at
`POST /internal/v1/render`:

```bash
curl -X POST http://127.0.0.1:8787/internal/v1/render \
  -H 'Content-Type: application/json' \
  -H "X-Djanki-Internal-Token: $DJANKI_INTERNAL_TOKEN" \
  -d '{"wikitext": "== History ==", "link_prefix": "/wiki/"}'
```

It returns `{"html": "..."}` with `X-Djanki-Contract: wikitext-renderer/1` and the
same token/body-size rules as the parse endpoint. An optional `images` object maps
file names to download URLs for `<img>` rendering, and an optional `interwiki`
object maps prefixes to URL templates. Set `DJANKI_PARSER_SERVICE_URL`
and Django's `RemoteWikitextParser.render_html` calls it; a different contract
version or a transport failure raises `parser_service_error` (HTTP 502).

## Conformance suite

The canonical cases are checked in at
[`apps/parser/contracts/render-v1.json`](../../apps/parser/contracts/render-v1.json).
Each case is `{"name", "wikitext", "html"}` and must match exactly.

Python uses `apps.parser.conformance`:

```python
from apps.parser.render import render_wikitext_html

check_renderer_conformance(render_wikitext_html)   # [] means pass
assert_renderer_conformance(render_wikitext_html)  # raises on failure
```

The test suite runs the cases against:

- `RegexWikitextParser.render_html`, the reference renderer;
- `FixtureRenderer`, a stub proving the contract is engine-neutral;
- an always-empty renderer, which must fail, proving the suite is not vacuous.

Run:

```bash
uv run pytest apps/parser/tests.py -q
```

## Versioning rules

The rules in [parse-v1](parse-v1.md#versioning-rules) apply unchanged. Adding tags or
turning previously escaped text into markup changes output and therefore requires
updating the checked-in fixture. Cite and SyntaxHighlight were added to v1 in one
step (ADR 0039) with new conformance cases; once a v1 implementation is deployed
and versioned independently, a further tag or grammar change requires a new
fixture version and a new page here.
