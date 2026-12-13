# 0034 — Tag administration

- Status: Accepted
- Date: 2026-12-13

## Context

ADR 0026 introduced `core.ChangeTag` and `core.RevisionTag` and the tag write path
in `apps/core/services/tags.py`. Editors could apply tags, recent changes and
revision history could filter by them, and `manage.py seed_change_tags` created
the MediaWiki built-ins. Tag *definitions*, however, were reachable only from a
shell or a service call: there was no `Special:Tags`, no REST administration
endpoint and no MediaWiki `list=tags`, so operators could not inspect usage,
define a site-specific tag, or retire one without touching Python.

MediaWiki treats the tag vocabulary as site data. A tag must exist before it can
be applied, deactivation stops new applications without rewriting history, and
the registry is broadly readable while mutation is restricted to
`managechangetags`. Djanki already has the same split as two permissions on
`core.ChangeTag`: `core.manage_change_tags` for definitions and activation, and
`core.apply_change_tags` for edits.

## Decision

1. **One administration surface over the existing service.** All three new
   front ends call `define_change_tag` and `set_change_tag_active`. No new write
   path, model, migration or permission is introduced. `define_change_tag`
   updates only the non-empty presentation fields and keeps the active flag and
   original definition actor/time; `set_change_tag_active` flips only `active`.
   The `RevisionTag.tag` foreign key remains `PROTECT`, so retirement is
   deactivation, never deletion.
2. **Web UI at `Special:Tags`.** `GET/POST /special/tags/`
   (`wiki-special-tags`) lists the registry with name, display name,
   description, active state, usage count, definer and definition time.
   Filters are `q` (name/display name/description substring) and `active`
   (`all`, `active`, `inactive`). The listing paginates at 50 and is readable
   with `core.read`; the definition form and both toggle buttons are rendered
   and accepted only with `core.manage_change_tags`. POSTs are CSRF-protected,
   report success through the messages framework, and re-render validation or
   unknown-tag errors without writing. `/wiki/Special:Tags` redirects to the
   canonical route. The special index gains a Tools entry behind the manage
   permission.
3. **REST.** `GET /api/v1/tags/` returns paginated registry rows with
   `usage_count` and accepts `name` (substring) and `active` filters.
   `POST /api/v1/tags/` defines or updates a tag.
   `PATCH /api/v1/tags/{name}/` sets `active`.
   `GET /api/v1/tags/{name}/revisions/` returns paginated applications with the
   revid, slug, page, revision timestamp/flags and applying actor. Reads require
   `core.read`; writes rely on the service's `core.manage_change_tags` check.
   Errors use the standard envelope; unknown names are `unknown_tag`.
4. **MediaWiki `list=tags`.** Parameters are `tgtag` (repeatable or
   pipe/comma-separated names), `tglimit` (1–500, default 10), `tgcontinue`
   (offset) and `tgprop` (`name`, `displayname`, `description`, `active`,
   `defined`, `count`). Unknown props are a `400` instead of being ignored.
   Rows expose `defined` as an ISO-8601 timestamp plus `definedby`, and `count`
   as the application count. A response with more rows emits the usual
   `continue: {"continue": "||", "tgcontinue": N}` token. The module requires
   `core.read` like the other list modules.
5. **Visibility for auditors.** The revision-application endpoint and the web
   usage count both read `RevisionTag`. The endpoint excludes revisions on
   deleted pages through `visible_pages`, always excludes deleted revisions,
   and hides suppressed revisions unless the caller holds
   `core.suppress_page`; it prefetches the revision and tag rows with
   `select_related`. The web listing and REST list annotate
   `Count("revisions")` once, so neither counts per row.

## Consequences

- Operators get three consistent views of one registry. Usage is visible before
  deactivating a tag, and a retired tag keeps every historical application.
- The definition service's "only non-empty fields update" rule means the REST
  and browser forms cannot clear a description by submitting a blank value.
  Clearing prose would need an explicit sentinel or a dedicated service change;
  that is intentionally out of scope so tag history stays predictable.
- `defined_by` is a nullable foreign key and `defined_by_name`/`defined_at` are
  snapshots. Deleting the definer's account does not lose the audit trail.
- Tag administration writes no revision and emits no operation log row. The
  registry is small, site-level configuration; application history is already
  auditable through `RevisionTag.applied_by` and the revision log.
- Because `list=tags` follows the adapter's existing offset continuation
  convention, inserts between pages can shift a row. That matches
  `recentchanges`, `search`, `usercontribs` and `logevents`.

## Rejected alternatives

- **A new `core.administer_change_tags` permission.** `core.manage_change_tags`
  already means exactly "define, activate and deactivate"; a second right would
  create two sources of truth for one action.
- **Deleting a tag to retire it.** `RevisionTag.tag` is `PROTECT` by design;
  deletion would either lose audit data or require nullable application rows.
- **A declarative special-page listing.** The page needs a POST form and per-row
  toggle controls, which the read-only `Listing` framework does not model. It
  reuses the special-page base template and static components instead.
- **Returning revision content in the auditor endpoint.** Auditors need to know
  which revisions carry a tag, not to re-read them; the brief row plus page and
  applying actor is enough and keeps visibility and query cost simple.

## Follow-up work

- Clearing an existing display name or description through the management
  surfaces if a wiki needs it.
- Tag application counts per page or namespace, and filtered recent changes
  links from the tag listing.
- Emitting a tag-definition operation log or hook event once the hook wiring
  workstream lands.
