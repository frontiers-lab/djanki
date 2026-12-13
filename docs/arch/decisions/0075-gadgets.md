# ADR 0075 — Gadgets

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0019](0019-mediawiki-namespace-interface-messages.md),
  [ADR 0055](0055-djanki-interface-namespace.md)

## Context

`Djanki:Common.css` and `Djanki:Common.js` already give interface
administrators one site-wide style and script. MediaWiki's Gadgets extension
adds a lighter mechanism on top: several independently named code bundles, some
enabled by default and some opt-in, selectable per account. Djanki had no
equivalent; the interface documentation listed "gadget registry" as a gap, and
the base template already reserved the insertion point after the common assets.

The feature has to fit the existing invariants:

- interface pages are source-of-truth revisions, projected for reads;
- namespace 8 is canonical `Djanki` with a `MediaWiki` compatibility alias, and
  storage keys on the namespace ID, not a prefix;
- writes must stay inside the core services, signals must not write domain
  state, and every function needs a docstring;
- no new runtime dependency, and no registry or locale edits from this work.

## Decision

### Definition pages

A gadget is a namespace-8 page `Djanki:Gadget-<name>` (or the legacy
`MediaWiki:Gadget-<name>`) whose main slot is a JSON object:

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

- `title` is required and non-empty; `description` is optional.
- `scripts` and `styles` are lists of page titles. At least one is required.
  References default to namespace 8 and may use either the canonical or legacy
  prefix; a reference in another namespace is rejected.
- `default` is a boolean (default `false`).
- `targets` is a subset of `desktop`/`mobile` (default `["desktop"]`).

`gadgets.py` treats a namespace-8 page as a definition only when its title
starts with `Gadget-` and does not end in `.js` or `.css`; those suffixes are
payload pages. The definition page is not a projection row: definitions are
read from the live current revision and parsed on demand, so no migration or
new model is needed and the revision history remains the audit trail.

### Validation

Parsing is total. Broken JSON, missing fields, unknown targets and invalid
references produce a `GadgetDefinition.errors` tuple instead of raising, so
`Special:Gadgets` can show every problem and one broken gadget cannot break the
page shell. Each referenced asset must resolve through an active title binding
to a live, non-suppressed, non-redirect namespace-8 page with a current,
non-suppressed revision. The asset main-slot text is concatenated into the
definition.

### Caching

Definitions and asset text are cached under `djanki.gadgets.<generation>`.
`apps.interface.services.projection` calls `invalidate_gadget_cache()` beside
`invalidate_interface_cache()` on every namespace-8 create, edit, delete,
restore and suppression change. The writing process therefore sees the new
payload immediately; the 60-second TTL is only a cross-process backstop. A
cache backend failure is logged and must not fail the write.

### Selection

`UserPreferences.gadgets` is a nullable `JSONField` (user migration 0021).
`None` means "no explicit choice yet: use the definitions' defaults", while a
list is the complete enabled set, so a reader can also turn a default gadget
off. Anonymous readers receive the defaults. Stored names that no longer name a
valid gadget are ignored. The Preferences "Gadgets" section renders the valid
definitions as checkboxes and saves the complete checked set.

### Injection

`context_processors.interface_assets` extends the existing site-asset mapping
with `gadget_css` and `gadget_js`, concatenated from the enabled definitions in
page-title order. `webui/base.html` injects styles after `Common.css` and scripts
after `Common.js`. Both are trusted interface-administrator content and use the
same `|safe` treatment as the common assets. A request user agent selects the
`desktop` or `mobile` target bucket. A no-JavaScript reader still receives the
ordinary server-rendered page; only the gadget behaviour is absent.

### Administration

`GET /special/gadgets/` lists every definition with its assets, default, targets
and validation errors, and links to the source pages. It requires
`core.edit_interface`, matching the edit gate on namespace-8 content. The
special-page index links it only for those holders, and `/wiki/Special:Gadgets`
redirects to it.

## Consequences

- Gadgets reuse the interface namespace, permission model and projection cache
  invalidation; no new model, table or registry page is introduced.
- The definition schema is intentionally small. There is no per-skin target,
  dependency ordering between gadgets, `rights` gate or package-style resource
  loading; `targets` only separates desktop and mobile.
- Default gadgets reach anonymous readers; opt-in gadgets need an account. This
  mirrors the existing common asset behaviour and avoids a preference lookup for
  anonymous requests.
- Configuration text that must stay out of the message registry (for example
  the new special-page labels) is rendered as plain template text, keeping
  `extract_interface_messages --check` unchanged by this ADR.

## Testing

`apps/interface/tests/test_gadgets.py` covers parsing and validation, missing
and suppressed assets, the legacy alias, default versus opt-in selection,
per-user isolation, explicit empty selection, target filtering, page-shell
injection order after the common assets, no-JavaScript fallback, cache
invalidation on an asset edit, the Preferences save path and the
`core.edit_interface` gate on the special page.
