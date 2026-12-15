# Markdown Renderer Contract v1

Status: current. Contract name `markdown-renderer`, version `1`.

Djanki's native content language is Markdown (ADR 0015). Wikitext remains the
compatibility content model with its own [render-v1](render-v1.md) contract.

## Request

One Markdown document plus an optional link prefix and the same render maps as
render-v1: an `images` object, an `interwiki` object, an `existing_titles`
array (presence, even empty, enables red links), a `thumbnails` object keyed by
file name then pixel width, and a `media` object mapping file names to MIME
types. Templates and parser functions are expanded by the caller before
rendering. All maps are additive: absence keeps the previous output.

## Response

Escaped HTML produced by CommonMark, with:

- raw HTML disabled (source `<script>` is escaped),
- `[[Target|caption]]` wiki links (category links hidden, file links/images as in
  render-v1, including red links, interwiki links, exact-width thumbnails and
  audio/video media markup from the render maps),
- GFM tables (`thead`/`tbody`, `text-align` styles only where the delimiter row
  declares an alignment),
- CJK emphasis: `**粗体**` / `*斜体*` work adjacent to Chinese text and punctuation
  without requiring spaces.

Everything else follows CommonMark (headings, lists, code fences, links, emphasis,
paragraphs). Generated wiki-link and image HTML is escaped; the renderer never
passes source HTML through.

## Conformance suite

Canonical cases are checked in at
[`apps/parser/contracts/markdown-v1.json`](../../apps/parser/contracts/markdown-v1.json).
Python uses `apps.parser.conformance`:

```python
from apps.parser.markdown import render_markdown
check_markdown_conformance(render_markdown)   # [] means pass
```

Tests run the suite against the reference renderer, a fixture-replay stub and a
deliberately broken renderer. Two implementations now pass the fixture: the Python
renderer and the Rust service (`services/parser`, `cargo test`). The Rust service
serves `POST /internal/v1/render-markdown` with
`X-Djanki-Contract: markdown-renderer/1`; set `DJANKI_PARSER_SERVICE_URL` and the
Django remote adapter uses it.

## Versioning rules

Additive fields are compatible within v1; changing escaping, link semantics or the
CJK emphasis rules requires a new fixture version.
