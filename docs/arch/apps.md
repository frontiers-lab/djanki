This is the Project's Architech on Django Apps Documentation.

For all the Project's Architech Documentation, please go to the [Architect Doc Index](index.md).

For all the documentation, please go to the [All Doc Index](../index.md).

For the App Documentation, please go to the [Apps Doc Index](../apps/index.md).

WARNING: If you write a code, you MUST write arch in the specific doc file in the [docs folder](..), and doc string on the function!!!

## Apps
The project has the apps following:
- [abuse](../../apps/abuse) \([doc](../apps/abuse/index.md)\): Native abuse-filter definitions, the closed rule language, revision-boundary evaluation, append-only match log and special-page administration (ADR 0062).
- [api](../../apps/api) \([doc](../apps/api/index.md)\): For API related functions. (REST API, MediaWiki API compatibility layer)
- [core](../../apps/core) \([doc](../apps/core/index.md)\): Page storage, revisions, slots, titles, redirects, structured protection, permissions and routing services.
- [checkuser](../../apps/checkuser) \([doc](../apps/checkuser/index.md)\): Private append-only CheckUser event trail, bounded user/IP/user-agent lookups, superuser-only investigation UI and retention (ADR 0063).
- [echo](../../apps/echo) \([doc](../apps/echo/index.md)\): Private in-app notifications, per-account delivery preferences and the Thanks action.
- [extension](../../apps/extension) \([doc](../apps/extension/index.md)\): Typed hook contracts, plugin manifests, entry-point discovery and introspection.
- [file](../../apps/file) \([doc](../apps/file/index.md)\): File metadata, uploads/downloads, permissions, move events, description pages (license/description/categories/aliases), the title-sync projection and the file-usage projection.
- [interface](../../apps/interface) \([doc](../apps/interface/index.md)\): MediaWiki-namespace interface messages, site CSS/JS and the AllMessages catalogue.
- [parser](../../apps/parser) \([doc](../apps/parser/index.md)\): Wikitext and Markdown fact/render engines registered at the core parser boundary; the Rust service implements the parse, render and markdown-parser contracts.
- [property](../../apps/property) \([doc](../apps/property/index.md)\): Category binding projection derived from the core properties slot, plus rebuild services.
- [search](../../apps/search) \([doc](../apps/search/index.md)\): Database search projection plus the Rust search service behind the search contract.
- [special](../../apps/special) \([doc](../apps/special/index.md)\): Operation log, declarative `/special/` listings, maintenance actions and the read-only special-page views.
- [user](../../apps/user) \([doc](../apps/user/index.md)\): Users, groups, permissions, block history, login/logout.
- [webui](../../apps/webui) \([doc](../apps/webui/index.md)\): For Web UI related functions. Presenting the page to users visiting via web browsers.

## Language boundaries

Apps are the current in-process modular monolith. They are also the seam for future
components: a component may be replaced by a service in another language only behind
a versioned contract, single data ownership and a conformance suite. Parser and search
are Rust-first; the stateless read/gateway tier may use Go. See
[ADR 0014](decisions/0014-replaceable-components-and-language-neutrality.md) and
[Components](components.md).

## Architecture decisions

See the [ADR index](decisions/index.md) for the unified revision model, global revid,
title bindings, normalization, permission ownership, DRF API and migration reset.
