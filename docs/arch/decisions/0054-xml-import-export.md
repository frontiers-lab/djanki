# ADR 0054 — MediaWiki-compatible XML export and restricted import

- **Status:** Accepted
- **Date:** 2026-12-13
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0015](0015-markdown-native-content-language.md),
  [ADR 0020](0020-typed-hooks-and-plugin-host.md),
  [ADR 0030](0030-typed-hook-completion.md)

## Context

Operators need to move pages between Djanki and other MediaWiki-family wikis.
A full dump/restore format is large and ties the application to MediaWiki's
internal schema, but the `Special:Export` / `Special:Import` pair is a familiar,
small interchange surface: a wiki document containing site information and one
element per page, with each page carrying its revisions.

Djanki's storage differs from MediaWiki's: the primary title is projected through
`TitleBinding`, the main content is a `Content` row with a `content_model`, and
every write must pass through `create_page()` / `edit_page()`. The import cannot
write tables directly without bypassing permissions, protection, blocks,
blacklists, hooks and projections. It also must not trust an uploaded XML
document: Python's standard XML parser expands internal entities and MediaWiki
documents are untrusted input.

## Decision

### Interchange subset

The exporter and importer share one deliberately limited subset of the
MediaWiki export 0.10 schema (0.10 and 0.11 are accepted on import):

```xml
<mediawiki xmlns="http://www.mediawiki.org/xml/export-0.10/" version="0.10" xml:lang="en">
  <siteinfo>
    <sitename>…</sitename>
    <base>…</base>
    <generator>Djanki …</generator>
    <case>first-letter</case>
  </siteinfo>
  <page>
    <title>…</title>
    <ns>0</ns>
    <id>…</id>
    <revision>
      <id>…</id>
      <parentid>…</parentid>
      <timestamp>2026-01-01T00:00:00Z</timestamp>
      <contributor><username>…</username><id>…</id></contributor>
      <comment>…</comment>
      <minor />
      <model>wikitext</model>
      <format>text/x-wiki</format>
      <text bytes="…" xml:space="preserve">…</text>
      <sha1>…</sha1>
    </revision>
  </page>
</mediawiki>
```

Anything outside this set is ignored on import: files, uploads, page
restrictions, move/delete logs, `<siteinfo>` details beyond the four children,
and extra revision metadata. `<format>` and `<sha1>` are informational; the
importer never trusts them over the actual text and model.

### Export

`apps/core/services/xml_export.py` exposes:

- `select_export_pages(user, titles=None, prefix=None, namespace=0, limit=None)`
  returns an `ExportSelection` of pages plus a truncation flag.
- `stream_export(selection, user, history=False, lang=None, base_url=None)`
  returns an iterator of XML chunks. The read permission is checked eagerly
  before the iterator exists, and each page is re-checked while rendering.
- `export_xml(...)` joins the iterator for small documents and tests.

Selection semantics:

- Explicit titles are normalized and resolved through active `TitleBinding`
  rows. Redirects are **not** followed: exporting the title of a redirect
  exports the redirect page, matching `Special:Export`. Unknown, deleted and
  unreadable titles are skipped.
- A prefix matches active **primary** bindings in one namespace by the
  case-folded `normalized_title` key (NFC, underscores folded, whitespace
  collapsed). `Foo` matches `Foobar`; this is a prefix, not a word match.
- Explicit titles come first, then prefix matches; duplicates are removed. The
  limit defaults to 100 and is clamped to 1–1000.
- The current revision is exported by default. `history=True` exports every
  revision oldest first. Revisions with `suppressed` or `deleted` set are hidden
  from callers without `core.suppress_page`.
- A page the caller may not read is dropped from selection by `can(user,
  "read", page)`, which covers deleted/suppressed pages, a suppressed current
  revision and `SiteConfig.anonymous_read`.

The browser route wraps `stream_export()` in `StreamingHttpResponse` with
`application/xml; charset=utf-8` and an attachment filename, so a large history
export never has to be assembled as one string. Text and attribute values are
escaped, and characters XML 1.0 cannot represent are replaced with U+FFFD.

`<contributor>` exports the current username and local id for a registered
author, the IP for an anonymous revision with a recorded address, or the stored
name snapshot otherwise. `<model>` is the main slot's content model and
`<format>` maps it (`text/x-wiki`, `text/markdown`, `text/plain`, and so on).

### Import

`apps/core/services/xml_import.py` exposes `parse_export(data)` and
`import_xml(data, performer, conflict, assign_free_titles, dry_run)`.

Parsing rules:

- `data` must be `bytes` or `str`. Bytes are decoded as UTF-16 when they start
  with a UTF-16 BOM, otherwise as UTF-8 (a UTF-8 BOM is accepted). The decoded
  document has a 10 MiB hard ceiling.
- `<!DOCTYPE` and `<!ENTITY` are rejected case-insensitively on the decoded
  text **before** `xml.etree.ElementTree.fromstring()` runs. This blocks external
  entity references and internal entity expansion; ElementTree is never given a
  parser that resolves external entities.
- After parsing, the tree is walked iteratively under a 200,000-element and
  depth-64 ceiling. The document must have a `<mediawiki>` root of version 0.10
  or 0.11 and 1–1,000 `<page>` elements.
- Each page may carry up to 5,000 `<revision>` elements. Every revision's
  `<text>` must be character data of at most 2 MiB UTF-8; nested elements in
  `<text>` are rejected. `<model>` is `wikitext` (also the default when missing),
  `markdown` or `text`. `<ns>`, when present, must agree with the namespace parsed
  from `<title>`. Titles use the standard `normalize_title()` rules.
- The latest revision is selected by the greatest parsed `<timestamp>`, with
  document order as the tie-break. An invalid latest revision is a page error;
  malformed older revisions do not block the latest revision.

Page errors (bad title, unsupported model, oversized text, duplicate title,
permission denial, model mismatch with an existing page) are returned per page;
the remaining pages in the same document still run.

Import rules:

- The performer must hold `core.import_data`. Each page is then written through
  `create_page()` or `edit_page()` as the importing account, so ordinary edit
  permission, page protection, blocks, the title and spam blacklists, interface
  namespace rules and hooks apply per page. The import right is not a bypass.
- A page with no active title is created. An existing page is skipped under
  `no_overwrite` / `createonly`, or receives the imported text as a new revision
  under `overwrite`. `createonly` is accepted as the MediaWiki spelling of
  `no_overwrite`.
- `assign_free_titles=True` replaces a skip with a generated free title
  (`Title (imported)`, `Title (imported 2)`, …) when the title is taken. Titles
  claimed earlier in the same document are excluded, and the search is bounded.
- Importing does not change an existing page's main content model. A mismatch is
  reported as an error instead of silently reinterpreting the text.
- After the page service commits, the new revision's header is updated in place:
  `created_at` from `<timestamp>` when present, and `author`/`author_name`/
  `author_ip` from `<contributor>`. A username that maps to a live local account
  is attributed to that account; an unknown username is kept as an anonymous
  name; an IP is validated and stored as `author_ip`. The importing account
  remains the actor for permission checks, hooks and the operation log.
- `dry_run=True` runs parsing, title/collision checks and permission checks but
  performs no writes. Results use `would_create` / `would_update`.

The browser route requires `core.import_data`, accepts a 10 MiB upload, exposes
the conflict policy, free-title option and dry-run checkbox, and renders one row
per page. A real run records one `import.completed` operation event with counts
only (no titles or text); a dry run records nothing.

## Consequences

- Operators get the familiar `Special:Export` / `Special:Import` workflow with a
  small, understandable document, and imported edits still respect every
  permission and lifecycle rule.
- Only the latest revision per page is imported. This is a deliberate
  simplification: replaying a full history would multiply write cost, bypass
  the "one revision per edit" auditing assumptions and make conflict handling
  ambiguous.
- Export is streaming and bounded, but selection is still a page-by-page
  permission check. A very large full-history export is intentionally limited to
  1,000 pages per request.
- The importer cannot recreate properties that are not derivable from main text
  (aliases, infobox rows, redirects to local page ids, file metadata). Those are
  rebuilt from the imported text where possible and otherwise absent.
- XML 1.0 allows only a subset of Unicode code points. Export replaces other
  control characters with U+FFFD rather than emitting an invalid document;
  import rejects documents that are not well-formed.
- No model, migration, permission or dependency is added. `core.import_data` and
  `core.export_data` already exist, and `core.read` / `core.edit_page` remain the
  read and per-page write gates.

## Rejected alternatives

- **`defusedxml`.** It would be a new runtime dependency. Rejecting
  `DOCTYPE`/`ENTITY` on decoded text, bounding the document and never enabling
  external resolution gives the same protection for this restricted subset.
- **Feeding the raw upload straight to ElementTree.** Internal entity expansion
  runs during parsing, so a size check after parsing would be too late.
- **Writing `Content`/`Revision` rows directly.** That would bypass permissions,
  projections, hooks, change tags and the operation log.
- **Importing every revision.** It would turn one upload into an unbounded write
  burst, complicate `base_revid` semantics and make per-page failure reporting
  much harder to reason about.
- **Silently converting an existing page's content model.** It would reinterpret
  stored text under a different renderer. The model mismatch is an explicit
  error.
- **Following redirects during export.** MediaWiki exports the redirect page
  itself, and following the chain would make the exported title disagree with
  the page it names.
