# File App

The file app stores uploaded content through Django's configured storage backend,
keeps immutable `FileRevision` metadata, and ties each file to a same-titled
File-namespace description page.

Storage keys are opaque `uploads/<uuid4hex>` paths: they contain no user input and
no extension. Downloads use `application/octet-stream` and
`Content-Disposition: attachment`; inline responses are limited to raster image
types. Production must not web-serve `MEDIA_ROOT` directly, and
`SECURE_CONTENT_TYPE_NOSNIFF` is set in the shared settings.

## Model

`file.File` stores:

- `title`, `namespace` (default 6), `storage_key`, `original_name`, `mime_type`
- `size`, `sha1`, `uploaded_by`, `is_deleted`, `created_at`

`file.FileRevision` stores the content key and metadata for every upload version.
Replacing an existing title requires the current `base_revision`; stale uploads
return a conflict and remove the uncommitted storage object.

## Description pages

A `core.Page` in namespace 6 with the file's primary title is the description page
(ADR 0021). Its main slot holds Markdown free text; `properties.file` holds
`description`, `license`, `author` and `source`; `properties.categories` and
`properties.titles.aliases` use the normal page machinery. The title is kept equal
to `File.title` by the `file_title` page-title projection, so property edits and
`move_page` renames stay in sync, and a conflicting file title rolls the revision
back.

`upload_file()` accepts `main`, `description`, `license`, `author_text`, `source`
and `categories`. A new file gets an empty description page when the uploader may
`core.edit_page`; a version upload creates one only when metadata is supplied, and
an existing page is never overwritten. `webui` and the REST upload expose the same
fields. `description_page()`, `description_properties()` and the
`file.services.names` resolver are the shared lookup helpers.

Renaming a file follows page-move semantics (`core.move_page` + `core.edit_page`);
`file.move_file` remains declared for compatibility but is deprecated and no longer
checked. `backfill_file_pages [--user USER] [--dry-run] [--check]` creates missing
description pages and reports files/pages that drift apart.

`file.FileUsageBinding` is a rebuildable projection of `[[File:...]]` /
`[[Image:...]]` links in each page's current main slot, with release history. The
synchronizer dispatches on the content model: wikitext uses parse-v1 facts,
Markdown uses markdown-parser facts. Aliases and redirects resolve to the primary
file title through `resolve_file_names()`, so usage is attributed to the real file
and rendering finds the same `File`. The file app registers its synchronizer and
the page-title handler with `apps.core.projections`; page delete releases active
uses and restore re-synchronizes them. Use `rebuild_file_usage [--check]` to
reconcile or report drift, including after bulk renames.

## Representative page image (PageImages)

`file.services.page_images.representative_image(page, user)` derives a page's
representative image without a model, migration or projection. It parses the
current main slot through the parser boundary (Markdown facts for Markdown pages,
wikitext facts otherwise), walks the file links in document order, and returns the
first name that `resolve_file_names()` resolves to a live `File`. Missing and
deleted files are skipped; external or non-File embedded links never enter the
`images` facts. The helper returns an inline URL
(`/api/v1/files/{id}/inline/`) plus the `File:` title, and returns `None` for a
caller without read access so suppressed or deleted pages do not leak file
metadata. The lookup costs one parse and the bounded set of queries inside
`resolve_file_names()`, independent of the number of links.

File records store no pixel dimensions, so `PageImage.width`/`height` are always
`None`; the REST `page_image` object omits them and MediaWiki `prop=pageimages`
emits `source` without `width`/`height`. There is no server-side scaling, so a
`thumbnail` is the original URL and bytes. See
[ADR 0053](../../arch/decisions/0053-pageimages-and-citethispage.md).

`Meta.permissions` still declares `upload_file` and `move_file`; Django provides the
built-in `delete_file` and `view_file` permissions. `move_file` is deprecated:
renames require the page-move/edit permissions.

## Scope

- `POST /api/v1/files/` accepts multipart `file`, optional `title`,
  `base_revision`, `comment`, `description`, `license`, `author`, `source` and a
  `categories` list. The response includes the description summary.
- `GET /api/v1/files/{id}/` downloads a live file as an attachment subject to the
  site's read policy; `/inline/` serves allowlisted raster images inline.
- `GET /api/v1/files/{id}/revisions/` returns immutable metadata history.
- `POST /api/v1/files/{id}/move` renames a file and its description page using the
  page-move/edit permissions.
- Uploads are limited by `MAX_FILE_UPLOAD_BYTES` (20 MiB by default); production
  deployments should configure a durable storage backend and an appropriate limit.
