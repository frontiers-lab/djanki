# ADR 0052 — TemplateData parity

- **Status:** Accepted
- **Date:** 2026-12-13
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0025](0025-template-modules-and-category-sort-keys.md)

## Context

MediaWiki's TemplateData extension documents a template's parameters in a
`<templatedata>{ ... }</templatedata>` block on the template page. Editors and
VisualEditor read that JSON to build insertion forms; readers see a parameter
table when the template page itself is opened. Djanki templates already
transclude and support Lua, but they have no machine-readable parameter
metadata, so tooling has nothing to build on.

The core write path stores a complete page snapshot per revision and has no
generic JSON metadata store. Adding a `TemplateData` model would duplicate the
page's history, permissions and projection machinery and would need a migration.
The block is ordinary wikitext text, so storing it in the main slot keeps the
existing invariants: every update is a revision with `base_revid`, permissions
and protection.

The important correctness risk is that template expansion reads main-slot text.
If the JSON block is left in the text, a `{{...}}` inside a description or
default would be executed as template syntax, and the raw JSON would appear in
the rendered page.

## Decision

### Storage and parsing

- The block stays in the template page's main-slot text. No model or migration
  is added.
- `apps.template.services.templatedata` locates the first
  `<templatedata>` element, extracts its body and parses it with `json.loads`.
  Surrounding wikitext is irrelevant to parsing and is preserved byte-for-byte
  on update. When no block exists, an update appends one after a blank line.
- The parser validates a documented subset: top-level `description`, `params`,
  `paramOrder`, `format` and `maps`; per-parameter `label`, `description`,
  `type`, `required`, `default`, `example`, `aliases` and `suggestedvalues`.
  Parameter types, boolean flags, alias lists and map shapes are type checked.
  Unknown keys are preserved rather than rejected so data written for a newer
  MediaWiki release survives a round trip.
- Malformed JSON, empty blocks, non-object payloads and an unterminated opening
  tag raise `InvalidTemplateData` (API code `invalid_templatedata`) with a
  field-specific message.

### Inert metadata

TemplateData must never execute. `strip_templatedata()` removes complete blocks
before every consumer that could expand or render text:

- the browser reading view (so the JSON is not page content),
- `expand_templates()` when transcluding a template,
- template-binding extraction (so JSON braces do not create phantom bindings),
- tracking-category expansion during a page write.

An unterminated block removes the remainder of the text, which fails closed
rather than letting template syntax inside the JSON execute. Reading and
editing return the literal JSON values, including any `{{...}}` strings.

### Writes

`set_templatedata()` replaces the block and calls the ordinary
`edit_page()` service inside one `transaction.atomic()` block. This reuses the
mandatory `base_revid` conflict check, edit permission, protection, spam
blacklist, operation log, content deduplication and revision invariants. Only
Template-namespace pages are accepted. The browser editor at
`/templatedata/{title}` and the API at
`/api/v1/templates/{lookup}/templatedata` are thin front ends over the same
service; both enforce CSRF (browser) or the REST error envelope (API).

### Interfaces

- `GET` returns `{"title", "page_id", "base_revid", "templatedata"}` or a 404
  when the block is absent. Writes accept the structure nested under
  `templatedata` or flattened at the top level, but not both.
- The browser reading view renders the description and an ordered parameter
  table; the editor exposes the documented fields and preserves unedited keys
  on save.
- Listing TemplateData parameters in the content editor's template-insertion
  helper is a documented follow-up, not part of this change.

## Consequences

- TemplateData moves with the page revision history and inherits every existing
  permission and concurrency guarantee without a migration.
- Hand-editing the wikitext and using the structured editor can race; the
  `base_revid` check reports the conflict instead of silently overwriting.
- The schema subset is deliberately smaller than MediaWiki's full extension
  (for example `sets` and per-parameter `deprecated` are preserved but not
  interpreted). Supporting them later only requires extending validation and the
  editor; the storage format does not change.
- Consumers that render main-slot text directly must call
  `strip_templatedata()` first; the web renderer, transclusion and projections
  already do.

## Tests

```bash
uv run pytest apps/template/tests.py apps/api/tests/test_templatedata.py \
  apps/webui/test_templatedata_ui.py -q
```
