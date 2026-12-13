# Property App

The property app owns category projections. Titles live in the core `properties` slot
and are projected by `core.TitleBinding`; categories follow the same pattern.

## Source of truth

`properties.categories` accepts category titles as strings or as objects with an
optional sort key, plus an optional page-level `default_sort_key`:

```json
{
  "schema": 1,
  "titles": {"primary": "Main Page", "aliases": []},
  "categories": [
    "Category:Stubs",
    {"title": "Category:People", "sort_key": "Main, Page"}
  ],
  "default_sort_key": "Main Page"
}
```

Titles may be written with or without the `Category:` prefix. Normalization uses the
core title normalizer with namespace 14, so underscores, whitespace, Unicode and case
behave consistently with page titles. Categories in another namespace are rejected.
String entries are equivalent to an object with an empty `sort_key`.

The **effective sort key** is the explicit `sort_key`, else `default_sort_key`, else the
member page's primary title. It is stored on the binding at sync time so category
listings order in SQL; MediaWiki `prop=categories` returns it as `sortkey`.

The browser property editor at `/properties/{title}` writes this list through
`edit_page()`; it never writes `CategoryBinding` rows directly (ADR 0022). Categories
are edited as one row per category with an explicit remove checkbox, not as a
comma-separated string. Every page view shows its own categories, and a Category page
shows its subcategories separately from its ordinary members.
`GET /api/v1/categories/` lists categories that have active members, with per-category
counts; `GET /api/v1/categories/members/` and
`GET /api/v1/categories/bindings/` remain the member and history views.

## Tracking categories

`properties.tracking_categories` is a server-managed list written by the template
expansion enricher before a revision is created. Its canonical values are
`Pages with script errors` and `Pages with template loops`
(`apps/property/constants.py`). Client-supplied properties are stripped of the key
by `validate_properties`, so editors cannot forge or remove it; a main-text edit
recomputes it and a properties-only edit preserves it. `sync_category_bindings`
merges these titles with `properties.categories` and records
`CategoryBinding.is_tracking`.

Server-managed tracking categories are marked `is_tracking` and hidden from
ordinary page footers, the REST page payload and MediaWiki `prop=categories`
output. The built-in normalized set in `apps/property/constants.py` hides
those titles independent of whether a `Category:` page exists or contains
`__HIDDENCAT__`.
Suppression reviewers see them by default; other callers can request them with
`clshow=hidden`, and rows carry a `"hidden": ""` marker.

## `CategoryBinding`

- `page` FK, `namespace` (default 14), `display_title`, `normalized_title`
- `sort_key` (effective key; empty on rows created before sort keys and rebuilt lazily)
- `is_tracking` (true for server-managed tracking memberships)
- `created_revision`, `released_revision`, `created_at`, `released_at`
- partial unique active `(page, namespace, normalized_title)`
- indexes on `(namespace, normalized_title, released_at)` and `(page, released_at)`

Rows are never physically deleted. Removing a category releases its binding; the
former page association remains queryable. Multiple pages may belong to the same
category, so uniqueness is per page/category, not global.

## Services and selectors

- `sync_category_bindings(page, revision, properties)` — registered into the core
  projection registry (`apps.core.projections`) at startup, so every revision syncs
  categories without `core` importing this app. See
  [ADR 0011](../../arch/decisions/0011-projection-registry-and-parser-boundary.md).
- Moving or swapping category page titles revises member properties through the
  category-rename handler; category binding release history stays aligned with those
  revisions. The whole operation is atomic with the category page move.
- `rebuild_category_bindings(check_only=False)` — reconciles every live page from its
  current revision, including `is_tracking` and tracking membership drift. Pages
  written before tracking support acquire the key on their next main-text edit.
- `selectors.category_members(normalized_title, namespace=14, include_deleted_pages=False)`
  — active members of a category ordered by effective sort key then page id; member
  page titles resolve via prefetch (O(1) queries per listing). Rows written before
  sort keys existed fall back to the member's active primary title in SQL.
- `selectors.category_binding_history(normalized_title, namespace=14)` — full
  binding intervals, newest first.
- `selectors.hidden_category_keys(keys)` — batch detection of `__HIDDENCAT__` in the
  category page's current main slot (two queries regardless of category count).

## Hidden categories

A category page whose current main slot contains `__HIDDENCAT__` is hidden. Member
pages omit it from their category footer, the category page shows a "Hidden category"
notice, and the property editor still lists the row. The API keeps exposing the data.

Management command:

```bash
uv run python manage.py rebuild_category_bindings --check
uv run python manage.py rebuild_category_bindings
```

Soft-deleting a page releases its category bindings; restoring resynchronizes them.

## Removed legacy models

The old `Category` and `CategoryLog` tables (raw integer IDs, no foreign keys) were
removed and their migration reset. Do not reintroduce a second category source of
truth.

## Tests

```bash
uv run pytest apps/property/tests -q
```
