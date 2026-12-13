# ADR 0048: Interwiki prefix map

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0014](0014-replaceable-components-and-language-neutrality.md)

## Context

MediaWiki lets a wiki map a short prefix such as `w:` or `commons:` to another
wiki. `[[w:Main Page]]` then renders as an external link instead of an internal
red link. Djanki had no equivalent: the wikitext renderer treated every
`[[...]]` target as local content, and there was no site-managed registry for
cross-wiki prefixes.

The feature crosses three boundaries that need to stay separate:

- the registry is site configuration and therefore needs a permission and an
  audit trail;
- rendering is a replaceable component with a versioned contract, and the
  production path may be the Rust service rather than the Python renderer;
- parse facts drive the link projection and must not acquire rows that look like
  internal links.

## Decision

### Registry

`apps.core.models.InterwikiPrefix` stores one row per prefix:

- `prefix` is unique case-insensitively through a `Lower("prefix")` functional
  unique constraint, so `W` and `w` cannot both exist;
- `url_template` must be an absolute `http`/`https` URL containing `$1`;
- `is_local` and `language` are optional registry metadata. `is_local` does not
  change rendering: every registered prefix is an interwiki link;
- `created_at`/`updated_at` record the row's lifetime.

`apps.core.services.interwiki` owns validation, writes and lookup. A prefix must
match `[A-Za-z0-9_-]{1,64}`. The URL template must have an http(s) scheme, a
host and `$1`; whitespace and control characters are rejected. Every write calls
`require(actor, "edit_interface")`, runs in `transaction.atomic()`, emits an
`interwiki.added` / `interwiki.updated` / `interwiki.deleted` operation-log event,
and invalidates the cached render map.

The service exposes `interwiki_render_map()`, a cached `casefold(prefix) ->
url_template` mapping. The cache lives in Django's configured cache under
`djanki:interwiki:map:v1` with no timeout because the registry changes only
through the service, which deletes the key. The renderer receives this mapping
as a plain argument and never queries the database.

`resolve_interwiki_url(prefix, target)` is the shared substitution rule: the
target is trimmed, spaces become underscores, and the target is URL-quoted with
`/` kept as a path separator. A `#fragment` is preserved and quoted separately.
Resolution returns `None` for an unknown prefix or an empty target.

### Rendering

Both render-v1 implementations accept an optional `interwiki` object in the
render request (the Python boundary forwards it from
`render_wikitext(..., interwiki_map=...)`). A case-insensitive prefix match on
`[[prefix:Target]]` or `[[prefix:Target|label]]` produces
`<a class="external" rel="nofollow" href="...">`. The default label is the full
target including the prefix, matching MediaWiki's interwiki link text. Unknown
prefixes, an empty target after the prefix, and a leading colon (`[[:w:Foo]]`)
fall through to the existing internal-link, category and file rules.

The render-v1 wire shape is additive: `interwiki` is optional and absence means
"no interwiki links". No checked-in render fixture changes, and the Rust service
reads the map in `POST /internal/v1/render`.

### Parse facts stay unchanged

Parse-v1 still reports `[[w:Main Page]]` in `link_targets`. Interwiki prefixes
are site configuration that can be added or removed at any time, while parse
facts are derived at revision-write time and persisted in `LinkBinding` rows.
Making facts depend on the current registry would make old revisions change
meaning and would require a parser/contract change plus a Rust implementation
for no read-path benefit. The documented consequence is that a link to a
registered prefix may also appear as an internal link fact (for example in
"What links here" or the wanted-pages projection). This is deliberate: the fact
is the raw wikitext target, not a rendering decision. The renderer is the only
place where the registry is consulted.

### Browser surface

`Special:Interwiki` at `/special/interwiki/` lists every prefix and, for callers
holding `core.edit_interface`, renders a CSRF-protected add/update form and a
delete button per row. The listing needs only `core.read`. The page is linked
from the Special:SpecialPages Tools section under the same permission, and
`/wiki/Special:Interwiki` is a non-permanent redirect for MediaWiki parity.

## Consequences

- Operators can model cross-wiki links without editing code; changes are
  permission-gated and logged.
- The renderer stays database-free and both render-v1 implementations behave
  identically because the map is part of the request.
- Parse facts, the link projection and the parse-v1 fixture are untouched. A
  registered prefix may still appear as an internal-link fact; consumers that
  care about external destinations should consult the registry, not the fact
  table.
- The cache is process-local by default. With a shared cache backend every
  process sees invalidations through the shared key; with Django's default
  locmem backend each process rebuilds the map on its next render after a write.
- Prefix rename is delete plus add; the service does not rewrite historical
  facts, which is consistent with the facts decision above.

## Alternatives considered

- **Resolve interwiki in the parser and exclude it from `link_targets`.** This
  changes parse-v1, requires a fixture/Rust change, and couples persisted facts
  to mutable site configuration. Rejected.
- **Rewrite interwiki links to `[url label]` before rendering.** A pre-pass
  would also rewrite text inside `<syntaxhighlight>` and would not be part of the
  renderer contract. Rejected.
- **Keep the map only in the Python renderer.** The remote Rust renderer would
  silently disagree when `DJANKI_PARSER_SERVICE_URL` is set. Rejected in favour
  of an additive render-request field.
