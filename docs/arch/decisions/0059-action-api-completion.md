# ADR 0059 — Action API surface completion

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0045](0045-action-api-protocol-compatibility.md),
  [ADR 0050](0050-search-highlighting-and-opensearch.md),
  [ADR 0053](0053-pageimages-and-citethispage.md)

## Context

ADR 0045 established a deliberately small MediaWiki Action API adapter at
`/api.php`: one selector (`title`), one module family at a time, and
`format=json` only. Real MediaWiki clients increasingly send the shapes that the
adapter did not accept:

- plural selectors (`titles`, `pageids`, `revids`) and `meta=tokens`;
- `prop`, `list` and `meta` in a single request;
- `generator` selection feeding page props;
- continuation for property modules, not just lists;
- `compare`, `expandtemplates`, `purge`, `paraminfo`, `help` and `emailuser`;
- `format=xml`.

Rejecting these made otherwise portable clients fail even though Djanki already
had the underlying services (diff, template expansion, user email). The adapter
needed to compose existing read paths rather than grow new domain state.

## Decision

### Selectors

`action=query` accepts `titles` (pipe-separated), `pageids` and `revids`
(pipe- or comma-separated) in addition to `title`/`pageid`. Each resolved page is
returned in `query.pages`, keyed by its page id in the v1 shape. Ordering follows
the selector order and duplicates collapse.

- A missing entry in a plural `titles` selector becomes a MediaWiki `missing`
  page under a negative key (`-1`, `-2`, …, avoiding collisions).
- An unknown `pageids` value becomes `{"pageid": <id>, "missing": ""}` keyed by
  that id.
- An unknown `revids` value is `nosuchrevid`; a suppressed revision is likewise
  hidden from callers without the suppress-review right.
- The singular `title` selector keeps the historical `missingtitle` error.
- Non-numeric ids are `badvalue` errors with the parameter in `details`.

`revids` selects each revision's page; props are computed from that page's
current revision, matching how a page-keyed v1 response can be assembled without
inventing per-revision page objects.

### `meta=tokens`

`meta=tokens` returns CSRF-style values under `query.tokens`. All token types
(`csrf`, `edit`, `move`, `delete`, `watch`, `patrol`, `emailuser`, …) carry the
same Django CSRF token for the caller's session. Djanki authenticates through its
session and API credential classes and does **not** currently reject a missing
`token` parameter on write actions, so these values are compatibility metadata,
not a new authorisation gate. This is documented so clients do not assume the
tokens are enforced.

### Module composition

`prop`, `list` and `meta` are independent modules and may appear together. The
page section (when a selector or generator is present), each list module and each
meta module contribute to one `query` object. Every module's continuation key is
merged into one top-level `continue` object with the usual `"continue": "||"`
marker. `action=query` now chooses modules by presence rather than by a priority
chain.

### Generators

`generator=allpages` and `generator=categorymembers` select pages from active
title bindings and active category bindings, then feed
`prop=info|revisions|categories|links|images|pageimages`. Selection is bounded by
`gaplimit`/`gcmlimit` (1–500). `gapnamespace`/`gapfrom` narrow `allpages`;
`gcmtitle` names the category and `gcmnamespace` narrows member namespaces. The
generator's own rows are not returned as a list module; only `query.pages` is.

`list=categorymembers` is also available with `cmtitle`, `cmnamespace`,
`cmlimit` and `cmcontinue`. Membership comes from active
`property.CategoryBinding` rows, so moves and edits are reflected without a
rebuild.

### Continuation

Property modules gained continuation:

- `prop=revisions`: `rvcontinue` carries the last row's timestamp and global
  revid; `rvstart`/`rvend` bound the walk and `rvdir=older|newer` selects the
  direction. This is exact when timestamps collide because the revid is the
  tie-break.
- `prop=categories`, `prop=links`, `prop=images`: `cllimit`/`clcontinue`,
  `pllimit`/`plcontinue` and `imlimit`/`imcontinue` use integer offsets into the
  generated row list.
- `imageinfo`: `iilimit`/`iicontinue` page through immutable `FileRevision`
  history, with each row pointing at the matching revision download endpoint.
- Existing list-module continuations are unchanged.

Continuation keys are emitted only when the response is a single page target.
MediaWiki's prop continuation token does not name a page, so for a multi-page or
generator request each page is bounded by its module limit instead of returning
an ambiguous shared token. This is an explicit, documented limitation.

### New actions

- `compare` (GET/POST) compares two revisions or two titles through
  `apps.core.services.diff.diff_revisions` and returns `fromrevid`, `torevid` and
  an escaped HTML body.
- `expandtemplates` (GET/POST) runs the shared `expand_templates()` with an
  optional context title.
- `purge` (POST) resolves and authorises each title/pageid and returns the
  standard `purged` or `missing` rows. Djanki has no page render cache, so it is a
  validated compatibility no-op rather than a cache invalidation primitive.
- `paraminfo` (GET) returns static metadata from a small in-process registry.
- `help` (GET) returns static help text.
- `emailuser` (POST) delegates to `apps.user.services.email.send_user_email`, so
  confirmation, preference opt-outs, block and `user.send_email` checks all
  apply.

`setpagelanguage` is **not** implemented: Djanki has no per-page content-language
property. Content language comes from settings and `common.zh_variant` converts
display text; adding the action would need a new page property, projection and
render pipeline, which is outside this adapter-only change.

### `format=xml`

A small serializer (`apps.api.mediawiki.xml`) renders the existing logical
response object as XML under `<api>`. Dictionaries become nested elements, lists
become repeated `<item>` elements, scalars become text, `True` becomes an empty
element, and `None`/`False` render as empty/`false`. `query.pages` renders
MediaWiki-style `<page pageid="…" ns="…" title="…">` elements, and a top-level
`error` renders `code`/`info` as attributes. `format=json` is unchanged; PHP and
YAML formats are not added.

## Consequences

- Portable clients can batch selectors, modules and generators and use XML
  without a second response implementation.
- All new paths reuse existing services and permissions; no model, migration,
  dependency or permission is added.
- The adapter still rejects unknown parameters and module names rather than
  ignoring them, preserving ADR 0045's explicit-failure stance.
- Multi-page prop continuation is bounded per page instead of shared; a client
  that needs the full history of many pages should iterate them individually.
- `purge` and `meta=tokens` are compatibility surfaces: they validate and return
  the expected shapes but do not add cache or write-token enforcement.
- XML output is a rendering of the JSON-shaped dict; it is intentionally not a
  byte-compatible MediaWiki serializer, and it does not implement XML-specific
  module nuances.

## Rejected alternatives

- **Silently ignoring unsupported modules.** It hides client bugs and contradicts
  ADR 0045's explicit errors.
- **A second, module-specific XML serializer.** It would drift from the JSON
  shape; one generic renderer keeps both formats in sync.
- **Returning `-1` for every missing page.** Multiple missing entries would
  collide in the v1 page map; decrementing negative keys preserves them.
- **Emitting one shared prop continuation token for many pages.** The token does
  not identify a page, so a follow-up request could not know which history to
  continue; per-page bounding is deterministic.
- **Adding a page-language model for `setpagelanguage`.** It would introduce a
  projection and render-language pipeline for a compatibility action with no
  existing service.
- **A real purge cache/queue.** There is no page render cache to invalidate; a
  background invalidation system would be new infrastructure, not parity.
