# 0039 — Cite and SyntaxHighlight in render-v1

- **Status:** Accepted
- **Date:** 2026-12-13
- **Contract:** [render-v1](../../contracts/render-v1.md) extended with conformance cases
- **Spec:** MediaWiki bundled-extension parity (Cite, SyntaxHighlight)

## Context

MediaWiki ships Cite (`<ref>`, `<references/>`) and SyntaxHighlight
(`<syntaxhighlight>`, `<source>`) as bundled extensions, and imported pages rely on
both. Before this decision Djanki escaped their tags as literal text: citations
disappeared and code was unreadable.

The existing constraints stay in force:

- the renderer is a replaceable, versioned component (ADR 0014), so the Python
  fallback and the Rust service must produce byte-identical HTML;
- raw HTML from the source is never passed through; only a fixed set of generated
  tags is emitted;
- templates are expanded by `apps.template` before rendering, and expansion must
  remain presentation-agnostic;
- the Rust crate has no regex or highlighting dependency, and Python has no
  guaranteed Pygments install, so an implementation cannot rely on either for
  contract output.

## Decision

### One pre-processing stage in the renderer

Both extensions are handled in `render.py` / `render.rs` before block parsing.
Code is extracted first, then references, and each construct is replaced by an
opaque control-character token (`\0CODE<n>\0`, `\0REF<n>\0`, `\0REFLIST\0`).
Tokens survive escaping, so the normal inline and block renderer cannot
re-interpret their contents. The final HTML substitutes the rendered constructs
back in.

This is deliberately renderer-level, not an expansion stage. `expand_templates()`
only evaluates `{{…}}`; `<ref>` tags in a template are ordinary text that already
flows into the renderer. Collecting at the renderer therefore covers the page and
every transcluded template in one document-order pass, with no placeholder format
shared between apps.

### Cite semantics

- Numbering is the 1-based position of a footnote in document order.
- `<ref>text</ref>` and `<ref name="x">text</ref>` register a footnote;
  `<ref name="x" />` reuses the first definition's number.
- A duplicate definition with the same name keeps the first text and does not add
  an entry; if the first definition was empty, a later non-empty definition fills
  it. A self-closing reference to an undefined name creates an empty footnote so
  numbering stays deterministic.
- `<ref>` renders `<sup class="reference"><a href="#cite_note-N">[N]</a></sup>`.
  Footnote text is rendered by the normal inline pipeline and escaped.
- `<references/>` renders
  `<ol class="references"><li id="cite_note-N"><span class="reference-text">…</span></li>…</ol>`.
  `<references>…</references>` is accepted and its body ignored. Every marker
  emits the complete list.
- If references exist but no marker does, the renderer appends
  `<h2>References</h2>` and the list at the end. MediaWiki reports an error
  instead; Djanki chooses to keep the references visible and documents the
  difference.
- `group` and other attributes are ignored: v1 has one footnote list per page.

### SyntaxHighlight semantics

- `<syntaxhighlight>` and `<source>` render
  `<pre class="mw-highlight"><code class="language-LANG">escaped code</code></pre>`.
  Without a valid `lang`/`language` attribute the `language-*` class is omitted.
- A language is accepted only when it matches `[A-Za-z0-9_+.-]+`; it is still
  escaped in the attribute.
- Code content is always escaped and never parsed as wikitext, links, emphasis or
  references.
- v1 does not tokenize syntax and does not use Pygments. A colorizer in one
  implementation only would break Python/Rust parity and add a dependency;
  token colouring is additive future work under a new contract version.

### Contract and parity

The allowed generated-tag list in render-v1 grows to include `sup`, `span`, `pre`
and `code` (the image tags were already generated but are now listed too).
`apps/parser/contracts/render-v1.json` gains Cite and SyntaxHighlight cases, and
the Rust `render.rs` mirrors the Python algorithm exactly. Parse facts are
unchanged; Cite and SyntaxHighlight produce no new `ParsedWikitext` fields.

## Alternatives considered

- **Collect references in `apps.template`.** Rejected: expansion has no
  presentation authority, and a placeholder protocol would couple the two apps
  while adding nothing over the renderer pass.
- **Use Pygments when importable.** Rejected: output would differ between
  environments and from Rust, so the conformance suite could not pin it.
- **Allow a sanitizer and pass raw HTML through.** Rejected: it contradicts the
  existing security model and requires a render-v2 sanitizer decision.
- **Error on pages without `<references/>`.** Rejected for v1: a trailing section
  is more useful to readers, and the choice is deterministic and documented.

## Consequences

- Imported MediaWiki pages with citations and code now render meaningfully.
- A `<references/>` marker inside a paragraph yields the list inside that
  paragraph; authors should put the marker on its own line. The standalone marker
  path produces a block.
- Headings, tables and lists inside a footnote are not interpreted; footnote
  content uses inline rules only. This is intentionally smaller than MediaWiki's
  Cite and can be extended additively.
- No migration, model or parse-fact change is required.

## Tests

- `apps/parser/tests.py` covers named/reused/duplicate/undefined refs, the
  explicit marker, the trailing-section fallback, escaped footnote text,
  SyntaxHighlight language aliases, escaping and code-not-scanned behaviour.
- `apps/template/tests.py` proves a `<ref>` from a transcluded template survives
  expansion and is numbered with the page's own reference.
- The render-v1 fixture runs the same cases against the Python renderer and
  `cargo test --manifest-path services/parser/Cargo.toml`.
