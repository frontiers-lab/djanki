# 0077 — Frontend coherence pass: one sheet, loaded fonts, complete chrome i18n

- **Status:** Accepted
- **Date:** 2026-12-15
- **Amends:** [ADR 0023](0023-interface-redesign.md)

## Context

The interface had a design system on paper (tokens, layers, components,
accessibility notes) but the running site did not match it. An audit against a
seeded instance found the shell incoherent in ways a reader feels immediately:

- The self-hosted Literata/Schibsted Grotesk variable fonts shipped in
  `apps/webui/static/webui/fonts/` but no `@font-face` rule ever declared them,
  so every page silently fell back to system serif/sans.
- The header/sidebar/search "Create page" entry was gated on
  `perms.core.edit`, a permission that does not exist (`core.edit_page` is the
  real codename; only superusers passed the check). Ordinary editors had no
  visible way to create a page.
- Content floated directly on the page background with no sheet, while cards,
  tables and forms each invented their own width and elevation; several
  template classes (`field__help`, `chip-list`, `chip--tag`, `stack-form`,
  `message`, `rc-table`) had no rules at all, and the Echo stylesheet referenced
  undefined tokens (`--line`, `--ink-soft`).
- The Chinese chrome was half English: the quick start never compiled the
  gettext catalogues, ~80 strings (special-page catalog titles/descriptions,
  abuse-filter and notification strings, CheckUser) had no catalogue entries,
  and several templates (TOTP login/preferences, gadgets, sidebar help,
  recent-changes filters) hard-coded English outside `{% ui %}`.
- Native Markdown pages never got red links (`existing_titles` was only
  threaded through the wikitext path) and pipe tables rendered as literal
  paragraphs because the CommonMark preset leaves the table rule off.
- Search excerpts and OpenSearch descriptions showed raw source
  (`## 章节`, `[[页面]]`, table pipes).
- There was no favicon; every visit 404'd.

## Decision

Keep the server-rendered architecture — templates, the `{% ui %}` registry, the
gadget/`Common.css` seams, History-API fragment navigation — and make the
running interface match one coherent system instead of replacing it with a
SPA that would need a second routing, auth and i18n stack.

1. **One sheet.** `.main` is a single raised surface (border, radius, card
   shadow) for reading and utility pages alike; the header search is a compact
   field, not an oversized pill. Tokens keep their semantic roles; the palette
   moves to a cleaner neutral paper with a white sheet and deeper brand blue.
2. **Fonts actually load.** `@font-face` declarations for the shipped variable
   fonts (Latin + Latin-ext subsets, `font-display: swap`); CJK still falls
   through to system serif/sans.
3. **No unstyled classes.** Every class templates emit has a rule; Echo uses
   the shared tokens. A test pins the create-page gate to `core.edit_page`.
4. **Chrome i18n is complete for zh-Hans/zh-Hant.** Missing catalogue entries
   were added (special catalog, abuse filter, Echo, CheckUser, plurals),
   hard-coded template English moved behind `{% ui %}` with registry entries,
   and the README quick start compiles messages. English remains the source
   language; untranslated future strings still fall back per-key.
5. **Markdown parity.** `existing_titles`/`interwiki_map` thread through
   `render_markdown_text` (local engine, remote payload, web UI call sites) so
   red links work in native Markdown; the GFM table rule is enabled and prose
   tables are styled. Older Rust services ignore the new payload fields.
6. **Readable excerpts.** `plain_snippet_text` strips Markdown/wikitext syntax
   at display time in `search_snippet`; index rows need no rebuild.
7. **Search suggestions.** The header search box offers title suggestions from
   the existing `/api/v1/search/opensearch/` endpoint (debounced, keyboard
   navigable, ARIA combobox). The form still submits without JavaScript.
8. **Favicon.** `webui/favicon.svg`, referenced from the base template.

## Consequences

- No backend contract changes except additive OpenSearch/snippet text cleanup
  and additive markdown-render payload fields.
- `docs/apps/webui/design/` remains the reference; token values there were
  updated to match. The class API is unchanged, so `Djanki:Common.css` and
  gadgets keep working.
- Operators must run `compilemessages` (now in the quick start) or the chrome
  falls back to English — by design, per key, never broken.
