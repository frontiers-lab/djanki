# ADR 0056 — Wikitext render depth: verbatim tags, anchors, red links, images and galleries

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0014](0014-replaceable-components-and-language-neutrality.md),
  [ADR 0039](0039-cite-and-syntaxhighlight.md),
  [ADR 0048](0048-interwiki-map.md)

## Context

Render-v1 covers the block grammar editors use most (headings, links, lists,
tables, definitions, emphasis, Cite and SyntaxHighlight), but imported
MediaWiki articles still lose several primitives that appear in ordinary prose:

- `<nowiki>`, `<pre>`, `<code>`, `<br>`, `<hr>`, `<sup>`, `<sub>` and `----` are
  escaped as raw text instead of rendering;
- headings have no anchor ids, so `#Fragments` and a table of contents do not
  work;
- every internal link looks blue, including links to pages that do not exist;
- table cells only keep `class`;
- image links ignore `frame`, `frameless`, `upright`, alignment and `NNxNNpx`;
- `<gallery>` disappears into escaped text.

The renderer is replaceable and has two implementations (Python and Rust) that
must stay byte-identical. Any new output changes the contract fixture, so each
feature is additive but still requires one coordinated step.

## Decision

Extend contract `wikitext-renderer/1` with the following primitives. No new
dependency, tag passthrough or database access is introduced; every source
character outside generated tags is still escaped.

### Verbatim and inline tags

- `<nowiki>…</nowiki>` emits its content escaped with no inner parsing.
- `<pre>…</pre>` is a block that emits `<pre>escaped content</pre>`.
- `<code>…</code>` emits `<code>escaped content</code>` with no inner parsing.
- `<br>`, `<br/>` and `<br />` emit `<br>`; `<hr>`, `<hr/>` and `<hr />` emit
  `<hr>`.
- `<sup>…</sup>` and `<sub>…</sub>` render their content with the normal inline
  rules (links and emphasis) inside the generated tag.
- A line of four or more hyphens (`----`) emits `<hr>`.
- All verbatim elements are extracted before reference collection, so a
  `<ref>` inside `<nowiki>`, `<pre>`, `<code>`, `<syntaxhighlight>` or
  `<source>` is never collected. Every other raw tag remains escaped text.

### Heading anchors and table of contents

- Every heading keeps its existing `h1`–`h6` markup and gains a unique `id`.
  The slug reduces links to their label, drops emphasis marks, HTML tags and
  opaque tokens, collapses whitespace to underscores, and keeps Unicode
  letters/digits plus `_`, `-` and `.`; an empty result is `section`. Repeated
  slugs receive `_2`, `_3`, … in document order.
- `__TOC__` on its own line emits
  `<div class="toc"><ul><li><a href="#slug">visible text</a></li>…</ul></div>`
  at that position. The same block is available from
  `apps.parser.render.table_of_contents()` / `render::table_of_contents()`.
  The list is deliberately flat; nesting is future work.
- Headings inside table source are not part of the plan, because the table
  renderer owns those lines.

### Red links

- The renderer accepts an optional `existing_titles` set. When it is supplied,
  an ordinary internal link whose target key is absent gets `class="new"`;
  when it is absent, output is unchanged. Interwiki, category and file links are
  never red.
- The target key is contract-defined and namespace-less: remove a leading colon
  and `#fragment`, fold `_` to spaces, collapse whitespace and lower-case. The
  renderer never queries the database.
- The web UI and MediaWiki `action=parse` build the set with
  `core.services.links.existing_render_titles()`, which resolves the document's
  `link_targets` through the namespace registry, runs one bulk active
  `TitleBinding` query and returns the matching keys. Category and file targets
  are skipped. Rendering without a caller-supplied set (tests, offline use,
  other consumers) produces no red links.
- The set is request-scoped, not a global title cache: only links present in the
  document are resolved.

### Tables

- Tables accept `class`, `id` and `style`.
- Cells accept `class`, `id`, `style`, `colspan`, `rowspan` and `scope`.
  `colspan`/`rowspan` must be positive integers and `scope` must be one of
  `row`, `col`, `rowgroup` or `colgroup`; invalid values are dropped.
- Values are escaped, attribute order is fixed, and unknown attributes are
  ignored.

### Images

- `thumb`/`thumbnail`, `frame` and `frameless` wrap the mapped image in
  `<figure>`; a caption becomes `<figcaption>`.
- `frame` ignores explicit sizes, matching MediaWiki. `frameless` adds no size
  unless one is written.
- `left`, `right`, `center` and `none` add `mw-align-*`; `upright` (and
  `upright=NN`) adds `mw-upright` because the renderer has no intrinsic image
  dimensions.
- `NNpx` sets `width`; `NNxNNpx` sets `width` and/or `height`.
- The caller-supplied image map is still the only source of `src`; unmapped
  files keep the existing `<a class="file">` link.

### Gallery

- `<gallery>…</gallery>` becomes `<ul class="gallery">`. Each non-empty line is
  `name` or `name|caption`. A name present in the image map renders
  `<li><img …><span class="gallery-caption">…</span></li>`; an unmapped entry
  stays escaped plain text. Gallery attributes are ignored. The closing tag is
  required; without it the opening tag stays escaped text.

## Consequences

- Imported prose keeps its presentation, fragments resolve to real anchors, and
  editors see which links are wanted pages.
- Both implementations and the checked-in fixture changed together. The Python
  and Rust conformance runners now pass optional `images` and `existing_titles`
  inputs from a case, so red-link and image-option output is pinned rather than
  tested ad hoc.
- `TitleBinding` is the existence authority. A title that exists only as a
  released binding, a deleted page or an unregistered namespace is red, which
  matches the read path.
- Red-link resolution adds one parse and one bulk query per rendered wikitext
  document. Callers that do not need red links pay nothing.
- The TOC is flat and has no section numbering. Nested TOC, `__NOTOC__`,
  `__FORCETOC__` and per-section edit links remain future work.

## Rejected alternatives

- **Passing a resolver callback into the renderer.** It would make the contract
  non-serializable for the Rust service and put database access behind an
  interface that promises language neutrality. A set of precomputed keys keeps
  both implementations identical.
- **Normalizing the target key with the full namespace registry inside the
  renderer.** The Rust service has no registry. The caller resolves namespaces;
  the renderer only compares a documented key.
- **Raw HTML passthrough for unknown tags.** It would break the security model.
  Only the tags listed above are interpreted; everything else is escaped.
- **A global red-link cache.** Title existence changes on every move, delete or
  create; a request-scoped set is correct without invalidation.
- **Rendering `<gallery>` through the normal parser.** Gallery lines are not
  block structure and would otherwise become paragraphs; a dedicated block keeps
  the output deterministic.
