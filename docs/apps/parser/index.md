# Parser App

Djanki's native content language is Markdown (ADR 0015). Wikitext remains the
MediaWiki-compatibility content model. Rendering dispatches on the slot's
`content_model`.

`apps.parser` owns wikitext parsing. Core does not import this app; it depends only on
the boundary in `apps.core.services.parser` (`WikitextParser` protocol,
`ParsedWikitext`, `parse_wikitext`). This app registers its engine at startup. See
[ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md).

## Engine

`engine.RegexWikitextParser` is the first implementation:

- Redirect directives on the first line: `#REDIRECT`, `#redirect`, `#重定向`, with an
  optional colon. The link target is returned verbatim; callers normalize it with
  `apps.core.titles.normalize_title`.
- `[[Link]]` and `[[Link|caption]]` extraction into `link_targets` (captions and
  surrounding whitespace stripped).
- Basic `{{Template}}` and `{{Template|argument}}` target extraction into
  `template_targets`; expansion is implemented by `apps.template`.
- Heading extraction into `sections` (text only), category links into
  `categories` and file links into `images` (prefix and caption removed) using the
  configured category and file namespaces.
- Absolute `[https://… label]` URLs into `external_links` (deduplicated, http(s)
  only).

Not implemented yet (tracked in `docs/todo.md`): full template grammar and the
complete MediaWiki link/heading grammar. These extend `ParsedWikitext` without
changing call sites.

## Native Markdown

`apps.parser.markdown.render_markdown` renders CommonMark with raw HTML disabled,
wiki links (`[[Target|caption]]`), template/parser-function expansion performed by
the caller, and CJK-safe emphasis (`**粗体**` next to Chinese text/punctuation does
not require spaces). The contract is [markdown-v1](../../contracts/markdown-v1.md);
`apps.parser.conformance` runs its fixture; the Rust service serves `POST /internal/v1/render-markdown` with the same contract. `core.render_markdown_text()` is the
boundary used by the web UI and MediaWiki `action=parse`.

`RegexWikitextParser.parse_markdown` and the Rust `markdown::parse_markdown` extract
`[[...]]`, `{{...}}`, absolute http(s) inline/autolink URLs and `[[File:...]]` image
targets for the link, file-usage and template projections. This fact contract is
[markdown-parser v1](../../contracts/parse-markdown-v1.md), served as
`POST /internal/v1/parse-markdown`; `core.parse_markdown_facts()` is the Django
boundary.

## Wikitext compatibility



[ADR 0014](../../arch/decisions/0014-replaceable-components-and-language-neutrality.md)
makes the parser a replaceable component. Two implementations satisfy parse-v1:

- **Rust service** — `services/parser` (`cargo test` runs the
  checked-in parse-v1 and Markdown fact fixtures). It serves
  `POST /internal/v1/parse`, `/internal/v1/parse-markdown` and the render routes on
  `DJANKI_PARSER_BIND` (default `127.0.0.1:8787`), gated by
  `DJANKI_INTERNAL_TOKEN`.
- **Python engine** — `engine.RegexWikitextParser`, kept as the development, test
  and offline fallback.

Django selects the implementation at startup: when `DJANKI_PARSER_SERVICE_URL` is
set, the boundary registers `remote.RemoteWikitextParser`, which calls the Rust
service over HTTP for both parse-v1 and render-v1 (`/internal/v1/parse` and
`/internal/v1/render`); otherwise it registers the in-process engine and renderer.
The remote client opens internal URLs through `common.utils.internal_urlopen`,
which ignores system and environment HTTP proxies — the shared
`X-Djanki-Internal-Token` must never be forwarded to an ambient proxy, and a
localhost sidecar must stay reachable when the desktop has a proxy configured.

```bash
cargo test --manifest-path services/parser/Cargo.toml   # contract tests
cargo run --release --manifest-path services/parser/Cargo.toml

DJANKI_INTERNAL_TOKEN=dev-token \
DJANKI_PARSER_SERVICE_URL=http://127.0.0.1:8787 \
uv run python manage.py runserver
```

The Rust service returns the parse-v1/render-v1 shapes with
`X-Djanki-Contract` headers; the client rejects a different contract version instead
of trusting it. Service failures surface as the `parser_service_error` domain error
(HTTP 502).

## Rendering

Before rendering, the caller expands templates through
`apps.template.services.transclusion`. `expand_templates_with_tracking()` returns
the expanded text plus tracking category keys for template loops and script
errors; a budget abort returns empty text. The renderer itself only escapes and
formats the expanded text, so module output still cannot inject raw HTML.
`mw.html` is not exposed (ADR 0027).

`render.RegexWikitextParser.render_html` (reached through
`apps.core.services.parser.render_wikitext`) renders headings, internal and
`[https://…]` external links, nested `ul`/`ol` lists, `{| ... |}` tables, `;`/`:`
definition lists, `'''bold'''`/`''italic''`, Cite references and SyntaxHighlight
code blocks to escaped HTML. Raw HTML is always escaped, including in link
captions. Templates are expanded by `apps.template` before rendering. The browser
UI consumes this output. The contract is
[render-v1](../../contracts/render-v1.md), with canonical cases in
`apps/parser/contracts/render-v1.json`. Empty category-only paragraphs are
omitted.

Render depth beyond the original primitives ([ADR 0056](../../arch/decisions/0056-parser-depth.md)):

- `<nowiki>`, `<pre>` and `<code>` are escaped with no inner parsing;
  `<br>`, `<hr>`, `<sup>`, `<sub>` and a `----` line render as tags. Verbatim
  extraction happens before reference collection, so a `<ref>` inside them is
  not a citation.
- Headings keep their `h1`–`h6` markup and gain a unique slugged `id`
  (`History`, `History_2`, …). `__TOC__` emits a flat `div.toc` list; the same
  list comes from `render.table_of_contents()`.
- An optional `existing_titles` set marks ordinary internal links to missing
  pages with `class="new"`. The renderer never queries the database:
  `core.services.links.existing_render_titles()` resolves the document's link
  targets against active `TitleBinding` rows and the web UI / MediaWiki
  `action=parse` pass the resulting keys. Omitting the set disables red links.
- Tables keep `class`, `id` and `style`; cells also keep `colspan`, `rowspan`
  and `scope`. Values are escaped and invalid sizes/scopes are dropped.
- Mapped images honour `thumb`/`thumbnail`, `frame`, `frameless`, `upright`,
  `left`/`right`/`center`/`none`, `NNpx` and `NNxNNpx`. The caller's `image_map`
  remains the only source of `src`.
- `<gallery>` renders `ul.gallery` items for mapped files with captions; an
  unmapped line stays escaped plain text.

Scribunto/Lua semantics and nested/numbered tables of contents are not
rendered; the supported grammar is complete for the checked-in contract.

### Thumbnail and media hints

The Python renderer accepts two optional maps in addition to `image_map` (ADR
0069):

- `thumbnail_map`: `{file name: {width: url}}`. A numeric `NNpx` width uses the
  matching URL when present and otherwise keeps the original URL; the `width`
  attribute is emitted either way.
- `media_map`: `{file name: MIME type}`. An allowlisted `audio/*` or `video/*`
  value renders `<audio controls src="…">name</audio>` or
  `<video controls src="…">name</video>` instead of an `img`.

The file app builds both maps (`file.services.files.render_file_maps()`) from the
resolved file links; the maps default to empty. The remote adapter forwards them
to the Rust service as the additive `thumbnails` and `media` request objects on
both `/internal/v1/render` and `/internal/v1/render-markdown`, and the Rust
renderer honours them like the Python renderer (exact-width thumbnail URL,
audio/video controls element). Older services ignore the unknown fields and
keep the original image URL and markup. The Markdown renderer likewise honours
`interwiki` and `existing_titles` and renders GFM tables, so native Markdown
pages get red links, interwiki links, thumbnails, media and tables on either
engine. MediaWiki `action=parse` passes the full map set for both content
models, matching the web UI.

### Interwiki links

Both render-v1 implementations accept an optional `interwiki` request object that
maps a case-folded prefix to an absolute URL template containing `$1`
([ADR 0048](../../arch/decisions/0048-interwiki-map.md)). When the prefix of
`[[prefix:Target]]` or `[[prefix:Target|label]]` is registered, the renderer emits
`<a class="external" rel="nofollow" href="...">`; the target has spaces converted
to underscores and is URL-quoted with `/` kept. The default label is the full
target including the prefix. Unknown prefixes, an empty target after the prefix
and a leading colon (`[[:w:Foo]]`) keep the internal-link, category and file
behaviour.

The Python boundary takes the map as
`render_wikitext(..., interwiki_map=interwiki_render_map())`. The Rust service
reads the same object from `POST /internal/v1/render`. No render fixture changes:
absence of `interwiki` means no interwiki links.

Parse-v1 facts are intentionally unchanged. `link_targets` still contains the raw
`[[w:Foo]]` target, because facts are persisted at revision-write time and must
not depend on mutable site configuration. A registered interwiki link can
therefore also exist as an internal-link projection row; the renderer is the only
place that resolves the prefix. This is documented in
[ADR 0048](../../arch/decisions/0048-interwiki-map.md).

### Cite and SyntaxHighlight

The renderer implements the MediaWiki bundled Cite and SyntaxHighlight
extensions at the render-primitive level ([ADR 0039](../../arch/decisions/0039-cite-and-syntaxhighlight.md)):

- `<ref>text</ref>`, `<ref name="x">text</ref>` and `<ref name="x" />` become
  `<sup class="reference"><a href="#cite_note-N">[N]</a></sup>`. References are
  collected in document order across the whole expanded document, so a
  `<ref>` produced by a transcluded template shares the page's numbering. A
  repeated name reuses its first number and a duplicate definition keeps the first
  text. Footnote text is rendered with the normal inline rules and escaped.
- `<references/>` (and `<references>…</references>`, whose body is ignored)
  renders `<ol class="references">` with one
  `<li id="cite_note-N"><span class="reference-text">…</span></li>` per footnote.
  If the page defines references but has no marker, the renderer appends
  `<h2>References</h2>` and the list at the end; this is a Djanki choice, not
  MediaWiki behaviour.
- `<syntaxhighlight lang="python">` and its `<source>` alias render
  `<pre class="mw-highlight"><code class="language-python">escaped code</code></pre>`.
  Only a safe `lang`/`language` value becomes a class; the code itself is
  escaped and never parsed as wikitext. v1 does no syntax tokenization, so the
  Python and Rust output is byte-identical (no Pygments dependency).

Both constructs are pre-processed into opaque tokens before block rendering, then
their HTML is substituted into the final document. This keeps raw HTML escaped and
prevents reference or code text from creating block structure.

## Contract and conformance

The versioned, engine-neutral fact contracts are
[parse-v1](../../contracts/parse-v1.md) for wikitext and
[markdown-parser v1](../../contracts/parse-markdown-v1.md) for Markdown. Their
canonical cases are `apps/parser/contracts/parse-v1.json` and
`parse-markdown-v1.json`; `apps.parser.conformance` runs both.
`check_parser_conformance()` / `check_markdown_conformance()` return failure lines
(an empty list means pass) and the `assert_*` helpers raise. The tests run the
suites against the regex engine, stub replacements and deliberately broken
implementations, so they cannot pass vacuously. A new engine is replaceable only
when both suites still pass (ADR 0014).

## Usage

```python
from apps.core.services.parser import parse_wikitext

parsed = parse_wikitext("#REDIRECT [[Foo]]")
parsed.redirect_target  # "Foo"
```

Without a registered parser, `parse_wikitext()` raises the `parser_not_configured`
domain error (HTTP 500).

## Tests

```bash
uv run pytest apps/parser/tests.py -q                     # boundary + remote client
cargo test --manifest-path services/parser/Cargo.toml     # Python/Rust fact + render contracts
```
