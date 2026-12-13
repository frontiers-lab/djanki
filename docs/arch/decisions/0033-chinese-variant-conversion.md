# ADR 0033 — Chinese variant conversion

- **Status:** Accepted
- **Date:** 2026-12-13
- **Contract:** [render-v1](../contracts/render-v1.md) (unchanged; conversion is an adapter step)

## Context

Djanki stores one canonical revision text and renders it to HTML through the
replaceable parser boundary. The site already shipped English and Simplified
Chinese interface catalogues, but Chinese readers expect MediaWiki-style
字词转换: the same page can be read in Simplified, Traditional or a regional
variant, and editors can write `-{...}-` markup to select terms per variant.

Three constraints shape the design:

- stored revisions, search-index text, API `content` fields and edit textareas
  must stay byte-for-byte canonical; conversion is a display concern;
- link destinations, template names, file names and HTML attributes are
  identifiers, not prose, so conversion must never rewrite them;
- the parser/renderer component is swappable and versioned. The Rust render-v1
  implementation must not gain a language parameter or vary its output.

The `zhconv` package (already a runtime dependency) supplies the character and
regional vocabulary tables. It knows `zh-hans`, `zh-hant`, `zh-cn`, `zh-sg`,
`zh-tw` and `zh-hk`; it does not know Malaysia, Macau or the script-qualified
`zh-hant-hk`/`zh-hant-mo`/`zh-hant-tw` tags MediaWiki also accepts.

## Decision

### Normalize every Chinese code in one helper

`common/zh_variant.py` is the language-neutral helper layer (no Django model
imports). It exports:

| Helper | Meaning |
| --- | --- |
| `ZH_VARIANTS` | `zh`, `zh-hans`, `zh-hant`, `zh-cn`, `zh-sg`, `zh-my`, `zh-tw`, `zh-hk`, `zh-mo`, `zh-hant-hk`, `zh-hant-mo`, `zh-hant-tw` |
| `normalize_variant(code)` | lower-cases and maps `_` to `-`; explicit `hans`/`hant` wins over a region; otherwise `cn`/`sg`/`my` imply Simplified and `tw`/`hk`/`mo` imply Traditional; other `zh-*` tags default to Simplified; non-Chinese returns `None` |
| `script_language_for(code)` | `zh-hans` or `zh-hant`, or `None` |
| `zhconv_code_for(code)` | nearest `zhconv` table (`zh-my` → `zh-sg`, `zh-mo`/`zh-hant-hk`/`zh-hant-mo` → `zh-hk`, `zh-hant-tw` → `zh-tw`) |
| `variant_for_request(request)` | middleware cache, then session `_language`, then the language cookie, then the active translation language |
| `convert_text`, `convert_markup`, `convert_html` | plain text, page source, and rendered HTML |

A non-Chinese configured language is a no-op in every helper.

### Catalogues map regional codes to a script catalogue

`settings.LANGUAGES` advertises English plus the eight reader-facing Chinese
options: 简体中文 (`zh-hans`), 繁體中文 (`zh-hant`), 大陆简体 (`zh-cn`),
新加坡简体 (`zh-sg`), 马来西亚简体 (`zh-my`), 台灣正體 (`zh-tw`),
香港繁體 (`zh-hk`) and 澳門繁體 (`zh-mo`).

Django would look for `locale/zh_CN`, `locale/zh_TW` and so on if those codes
were activated directly; shipping seven near-identical catalogues is wasteful
and drifts. `apps.webui.middleware.ChineseVariantMiddleware` instead records the
regional code on `request.zh_variant` for content conversion, then activates the
shared `zh-hans`/`zh-hant` catalogue. `variant_for_request` prefers the recorded
code, so `zh-tw` remains the content variant and the footer/`<html lang>`
selection while Django reads `locale/zh_Hant`.

`locale/zh_Hant/LC_MESSAGES/django.po` is generated from `locale/zh_Hans` with
English msgids preserved and non-empty `msgstr` values converted by
`zhconv.convert(..., "zh-hant")`. It is committed as a source catalogue; `.mo`
files remain build artifacts.

### `-{...}-` conversion markup

`convert_markup` understands the MediaWiki constructs:

- **Bare conversion** `-{text}-`.
- **Variant selection**
  `-{zh-hans:简体;zh-hant:繁體;zh-cn:大陆;zh-tw:台灣;zh-hk:香港;}-`.
  Exact code wins, then the script/regional family (`zh-tw` → `zh-hant`,
  `zh-hant-hk` → `zh-hk` → `zh-hant`), then `zh`, then a keyless default, then
  the first supplied value.
- **Rule flags.** MediaWiki prefixes a rule block with a single letter. `H`
  (hidden) and `A` (apply) both define page-scoped replacement rules and emit
  nothing; this implementation applies both in document order, page-wide. `T`
  is MediaWiki's title-conversion directive; Djanki does not convert titles, so
  the block is suppressed rather than displayed. Any other flag and any
  malformed or unclosed block is copied through literally, never raising.
- **Rule semantics.** A group such as
  `-{H|zh-hans:软件;zh-hant:軟體;}-` maps every other group term to the target
  variant's term. Macau/Malaysia and script-qualified tags use the family
  fallback above. Rules apply to visible prose, link captions and
  variant-selection bodies. The first definition of a source term wins;
  application runs to a bounded fixed point with cycle detection so a second
  conversion is a no-op and cyclic rules terminate.

### Render integration

The web UI page view, revision permalink and editor preview, the browser diff,
and the MediaWiki `action=parse` path apply conversion in this order:

1. expand templates from the stored source;
2. build the image map;
3. `convert_markup(expanded_source, variant)` — resolves `-{...}-` and converts
   visible source while protecting link targets, template invocations, URLs,
   HTML tags, table attributes and code;
4. render through the unchanged parse/render-v1 boundary;
5. run the `render.html` filter;
6. `convert_html(rendered_html, variant)` — converts text nodes only, skipping
   `script`, `style`, `pre`, `code`, `kbd`, `samp`, `textarea`,
   `translate="no"` and `class="… no-convert …"`. Tags, attributes, entities and
   whitespace are copied verbatim.

The Rust render-v1 service is unchanged: conversion is a caller-side adapter
step, so a renderer never needs to know a language variant.

### What is never converted

Stored `Content`/`Revision` text, search-index documents, REST/MediaWiki source
fields (`action=query&rvprop=content`), page titles, categories, link targets,
image/file names, HTML attributes and edit textareas keep canonical text. The
editor preview is converted because it is a display surface; the textarea it
accompanies is not.

## Consequences

- Readers can select a script or region in the footer without JavaScript, and a
  signed-in preference persists the same code.
- `zh_Hant` is maintained as a derived catalogue; a copy change requires
  regenerating it from `zh_Hans` and compiling both.
- Conversion protects identifiers by construction, not by post-hoc regexes on
  rendered HTML: destinations and attributes are never converted.
- The page source seen by plugins through `renderer.before_render`/
  `render.html` is already variant-converted; the stored revision remains the
  source of truth for every non-display consumer.
- Regional vocabulary fidelity is bounded by `zhconv`'s tables. Taiwan/Hong
  Kong terms are good; Malaysia and Macau map to their closest supported
  neighbours.
- Title conversion (`-{T|...}-`, MediaWiki's per-page title override) remains a
  display-title project, not part of this adapter.

## Rejected alternatives

- **Activate the regional code directly and ship one catalogue per region.**
  Duplicates six or seven catalogues and lets translations drift; Django's
  locale lookup cannot alias one catalogue to several codes.
- **Convert stored revisions on edit.** Destroys canonical text, breaks
  diffs/revision history, and makes the edit result depend on the reader's
  variant.
- **Add a `variant` parameter to render-v1.** Couples the swappable renderer to
  site language policy and changes a versioned contract for a display-only
  concern.
- **Regex-replace rendered HTML text globally.** Would rewrite `href`/`src`/
  `alt`, code samples and script bodies; the node-aware pass exists precisely to
  avoid that.

## Follow-up work

- MediaWiki `MediaWiki:Conversiontable` / `-{H|...}-` per-namespace tables.
- Display-title conversion and `-{T|...}-` support.
- A `Special:Variant` preview or per-page variant notice.
- Broader `zhconv` coverage for Malaysian/Macanese vocabulary if a maintainable
  table appears.
