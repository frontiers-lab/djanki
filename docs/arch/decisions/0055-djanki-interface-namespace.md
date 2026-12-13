# ADR 0055 — Display namespace 8 as `Djanki:`

- **Status:** Accepted
- **Date:** 2026-12-14
- **Amends:** [ADR 0019](0019-mediawiki-namespace-interface-messages.md)

## Context

ADR 0019 reused MediaWiki's namespace layout for interface messages: namespace 8
was named `MediaWiki`, namespace 9 `MediaWiki talk`, and every customization page
was addressed as `MediaWiki:<key>` or `MediaWiki:Common.css`. That name is
correct for MediaWiki, but Djanki is its own wiki. Users see `MediaWiki:` in page
titles, edit links, `Special:AllMessages`, the namespace registry and the
`siteinfo` API even though no MediaWiki installation is involved.

The namespace IDs are storage identifiers: pages, `TitleBinding` rows, the
`InterfaceMessage` projection and search exclusion all key on `8`, not on the
displayed prefix. Renaming the display name must not require a migration or a
rewrite of imported pages, which may legitimately have been created as
`MediaWiki:<key>` before this change.

## Decision

### Canonical name is Djanki

`NAMESPACE_NAMES[8]` is `"Djanki"` and `NAMESPACE_NAMES[9]` is `"Djanki talk"`.
The `MEDIAWIKI`/`MEDIAWIKI_TALK` constants remain because they name numeric IDs,
not display strings, and all internal namespace-8 logic continues to use them.
Every display surface — `namespace_name()`, `NormalizedTitle.full_title`,
`namespaces_info()`, `meta=siteinfo`, page titles, histories, search results,
notification emails and namespace dropdowns — therefore shows `Djanki:`.

Interface-message documentation and UI copy refer to `Djanki:<key>`,
`Djanki:Common.css`, `Djanki:Common.js` and `Djanki:Mainpage`. The projection is
unchanged: it still filters `page.namespace == MEDIAWIKI`, so no row is rewritten.

### Compatibility alias

`MediaWiki` and `MediaWiki talk` remain accepted prefixes. `NAMESPACE_ALIASES`
maps namespace 8 and 9 to those labels, and `_split_namespace()` in
`apps/core/titles.py` scans canonical names and aliases together. Matching is
case-insensitive and treats underscores and spaces as equivalent, exactly like a
canonical prefix. A title entered or imported as `MediaWiki:Foo` resolves to
namespace 8 and canonicalizes to the display title `Djanki:Foo`; the stored page
row and its namespace ID do not change. Aliases are never used for display or
for building links.

`DJANKI_NAMESPACES` entries may now declare an optional `aliases` list in
addition to `name` and `case`:

```python
DJANKI_NAMESPACES = {
    100: {"name": "Portal", "case": "first-letter", "aliases": ["Portals"]},
}
```

Entries that define exactly `name` and `case` keep working unchanged. Aliases
are validated like names (trimmed, non-empty, no colon or control characters)
and must not collide with any canonical name or other alias.

### API shape

`namespaces_info()` and `meta=siteinfo` add an `aliases` array to each namespace
entry, for example `{"id": 8, "name": "Djanki", "aliases": ["MediaWiki"], ...}`.
The existing `name`, `case`, `talk_namespace_id` and `*` fields keep their
meaning. The array is additive; clients that ignore unknown fields are
unaffected, and the canonical `name` is what the browser displays.

## Consequences

- No migration or data rewrite: namespace IDs and page rows stay as they are.
- Legacy `MediaWiki:` pages, imports and bookmarks keep resolving, while every
  canonical link and label uses `Djanki:`.
- Search exclusion, `core.edit_interface` checks and site-asset injection still
  key on namespace 8, so permissions and behavior are unchanged.
- The generated interface-message registry and gettext catalogues must be
  regenerated after the user-facing strings moved from `MediaWiki:` to
  `Djanki:`; translations are otherwise untouched.
