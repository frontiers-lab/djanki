# 0076 — Editable site sidebar through `Djanki:Sidebar`

- **Status:** Accepted
- **Date:** 2026-12-14
- **Amends:** [ADR 0019](0019-mediawiki-namespace-interface-messages.md),
  [ADR 0023](0023-interface-redesign.md), [ADR 0055](0055-djanki-interface-namespace.md)

## Context

ADR 0019 reserved `Djanki:Sidebar` (and the legacy `MediaWiki:Sidebar` alias) as
a follow-up but deliberately did not parse it. ADR 0023 rebuilt the shell around a
grouped sidebar and left the page contents static in
`apps/webui/templates/webui/_site_nav.html`. ADR 0055 renamed namespace 8 to
`Djanki`, so the documented customization page is now `Djanki:Sidebar`.

Operators already customize labels, the stylesheet and the script through
namespace-8 pages. Navigation is the remaining piece of the shell that requires a
deploy to change. It must stay safe: a navigation page is readable by every
visitor, so a malformed page must never break page rendering, inject executable
links or hide the map entirely.

## Decision

### Storage and fallback

`Djanki:Sidebar` is ordinary wiki content. It has no model, migration or second
editing system: the page revision is the source of truth and the existing
`InterfaceMessage` projection already exposes its text to the interface app.
History, diffs, watchlists, protection, patrol and the operation log work as they
do for every other page.

`active_sidebar_navigation(request)` in `apps/interface/services/sidebar.py`
reads the site-default override for the `Sidebar` key. When the page is absent,
empty, deleted, suppressed, redirected, over the size bounds or contains no
resolvable link, the function returns `None` and the template renders the static
groups in `_site_nav.html`. A valid page replaces the groups, not the containers:
the desktop `<aside>`, the `<details>` drawer, the `site-nav__*` classes and the
responsive breakpoints are unchanged.

### Syntax

```
* Section
** Label|Target
** Label|Target|Icon
```

- `* Section` starts a group. The text after `*` is the heading.
- `** Label|Target` adds a link. `Target` is one of:
  - an internal page title, alias or redirect;
  - an absolute `http` or `https` URL;
  - a site-relative URL starting with a single `/`;
  - a known `Special:` page name (`Special:RecentChanges`, `Special:Search`,
    `Special:NewPages`, ...).
- The optional third field names an inline sprite icon (`clock`, `search`,
  `upload`; see `webui/_icons.html`).
- Blank lines and lines beginning with `#` are ignored. `<!-- ... -->` comments
  are stripped, including across lines.
- A link before the first heading starts an implicit heading-less group.

Individual malformed lines are skipped and logged at debug level. A sidebar that
exceeds a hard bound is rejected as a whole so a runaway page cannot consume the
template render budget:

| Bound | Value |
| --- | --- |
| Raw text | 20,000 characters |
| Lines | 400 |
| Groups | 12 |
| Links per group | 20 |
| Links total | 80 |
| Heading / label / target / icon | 80 / 80 / 500 / 32 characters |

### Target resolution

- An internal title runs through `resolve_title()`, so aliases and redirects
  resolve to the canonical primary title. A missing, invalid or cyclic title
  drops the link. It deliberately does not create red links: the sidebar is a
  navigation aid, not a wanted-pages report.
- `Special:` names are case-folded with spaces and underscores removed, then
  looked up in a closed table of Djanki routes and declarative listing slugs.
  Unknown names are dropped; a typo never falls through to an article title.
- Absolute URLs accept only `http` and `https` with a host. Site-relative URLs
  start with one `/`; protocol-relative `//host`, backslashes, control characters
  and executable schemes (`javascript:`, `data:`, `mailto:`) are rejected.
- Labels, headings and URLs are rendered through Django's normal autoescaping.
  The service never marks sidebar text safe.

Active state is computed per request, not cached: a page link compares the
request's resolved namespace and normalized title (so an alias still marks the
canonical page), while URL and `Special:` links compare normalized paths. Cached
groups are never mutated.

### Cache and invalidation

The parsed and resolved tree is cached under
`djanki.interface.sidebar.v1.<generation>`, where `<generation>` is the existing
interface-message cache generation. Every
revision of a namespace-8 page calls `invalidate_interface_cache()`, which bumps
the generation, so the next request reparses immediately. The process-wide
60-second TTL bounds staleness when a target page is moved or deleted but the
sidebar text itself does not change.

Active state is request-specific, so it is applied after the cache read. The
cache therefore stores only the resolved tree and remains safe to share across
users.

### Permissions and surfaces

- Editing or creating `Djanki:Sidebar` requires `core.edit_interface`, exactly
  like the other namespace-8 pages.
- The sidebar renders an "Edit sidebar" link to `/edit/Djanki:Sidebar` only for
  holders of `core.edit_interface`.
- `Special:AllMessages` documents the syntax, states whether the page currently
  supplies the navigation, and links to the editor.

## Consequences

- Navigation changes need no deploy; the page history is the audit trail.
- The static tree remains the guaranteed fallback, so a fresh database, a
  deleted page or a typo in the page never leaves the shell without navigation.
- Because targets resolve inside the interface service, a moved target can be
  stale for up to the 60-second TTL even though a sidebar edit is immediate.
- The sidebar is language-neutral, matching the existing site-default
  `Djanki:<key>` resolution. A `Djanki:Sidebar/<language>` subpage is ignored.
- The render path pays one cache read per request and, on a miss, one title
  resolution per link. The cache generation bounds that work.
- No migration, new dependency, JavaScript or route is introduced.

## Rejected alternatives

- **Keep the static partial and edit a template.** No history, no per-site
  customization and no way to change navigation without a deploy.
- **Store the navigation in a settings table.** Loses page history, diffs,
  watchlists, protection and a second editing surface.
- **Render arbitrary wikitext in the sidebar.** Sidebar lines are a navigation
  grammar, not content; links and labels need a bounded, predictable shape.
- **Create red links for missing pages.** A global navigation entry that 404s is
  worse than no entry, and a mistaken title should be visible to the editor as a
  skipped line rather than to every reader as a broken link.
- **Fall back per invalid line only.** Hard capacity limits must reject the whole
  page; otherwise a pathological page can still spend the render budget.
- **Cache the active item too.** Active state is per request; caching it would
  mark the wrong page for every other reader.

## Follow-up

- Optional namespace filtering or per-user navigation is out of scope.
- Localized sidebar text would need either `Djanki:Sidebar/<language>` support or
  a message-key indirection; the current page is intentionally language-neutral.
