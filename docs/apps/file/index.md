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
- `size`, `width`, `height`, `exif`, `sha1`, `uploaded_by`, `is_deleted`,
  `created_at`

`file.FileRevision` stores the content key and metadata for every upload version,
including its own nullable `width`/`height` and bounded `exif` text (4000
characters). Replacing an existing title requires the current `base_revision`;
stale uploads return a conflict and remove the uncommitted storage object. The
browser file page lists the newest 50 versions with version number, timestamp,
uploader, size, MIME type, comment and a per-version download link, marking the
current version; the REST history endpoint paginates the rest. `GET
/api/v1/files/{id}/revisions/{revision_id}/download` streams one retained version
as an attachment. A version of a deleted file is visible only to callers who may
review deleted content.

## Optional image metadata

`file.services.media.extract_image_metadata()` fills `width`, `height` and `exif`
when the uploaded MIME type is an allowlisted raster type and Pillow is installed.
Pillow is an optional dependency, installed with `uv sync --extra images`; it is
not required for tests or for the rest of the application. The import is lazy and
every extraction failure is swallowed, so an upload never fails because metadata
could not be read. EXIF is stored as JSON with per-value bounds and is truncated to
the column limit; bytes are hex-encoded and non-JSON values are stringified. Without
Pillow the fields stay empty (`NULL`/empty string).

`width`/`height` are exposed on the file and revision REST serializers, and
`page_images.representative_image()` copies them into `PageImage` so the REST
`page_image` object and `prop=pageimages` clients can reserve layout space.

## Server-side thumbnails

`file.services.thumbnails.thumbnail(file_record, width)` generates a scaled raster
with Pillow on first request and caches it through the default storage backend
under:

```
thumbnails/<source-sha1>-<width>.<ext>
```

The cache is content-addressed, so an upload with new bytes always gets a new key,
identical content shares a variant, and no invalidation hook or projection is
needed. Only these widths are accepted: `120`, `240`, `320`, `640`, `800`, `1024`.
Only allowlisted raster images (`png`, `jpeg`, `gif`, `webp`, `avif`) are scaled; a
requested width at or above a known original returns `None`, and the caller keeps
the original URL. When Pillow is missing or generation fails, `thumbnail()` and
`thumbnail_url()` return `None` and the read path falls back to the original inline
URL.

`GET /media/thumb/<file_id>/<width>/` (route `file-thumbnail`) serves a variant
after `file_for_read()` applies the site read policy and file-deletion rules. A
non-allowlisted width or non-raster type is `404`; a caller without the read right
gets `403`. Responses use the original raster MIME type with
`Cache-Control: private, max-age=86400`. Without Pillow the endpoint redirects to
the original inline URL instead of erroring.

Deleting `MEDIA_ROOT/thumbnails/` is always safe: every variant is regenerable.
Variants of deleted files stay until that cleanup runs. Do not delete one variant
without checking for other files that share the same SHA-1.

## Media playback

The inline media endpoint (`/api/v1/files/{id}/inline/`) serves allowlisted audio
and video types inline with their declared MIME type, so `<audio>` and `<video>`
work under `SECURE_CONTENT_TYPE_NOSNIFF`. All other types remain
`application/octet-stream` attachments. The file page shows an
`<audio controls>` or `<video controls>` player for allowlisted types, and wikitext
or Markdown `[[File:Song.mp3]]` links render the same player through the renderer's
`media_map`. TimedText/captions are out of scope.


## Deletion and restoration

`file.services.files.delete_file()` soft-deletes the `File` row (`is_deleted=True`)
and removes its description page through `core.services.pages.delete_page()`, so
page protection, blocks, the `core.delete_page` right and title-binding release
behave exactly as for a page. The stored objects and every `FileRevision` row are
retained; nothing is purged. A legacy file without a description page is deleted
from the file row alone. `restore_file()` restores both records atomically, but
only when the file title is still free; a description page is restored through
`restore_page()`, which rebuilds its title and file-usage projections.

Deletion deliberately reuses `core.delete_page` rather than seeding a separate
`file.delete_file` group permission: the built-in Django permission exists, but
granting it through the standard groups would change every documented group size,
and file deletion is the same moderation action as deleting the description page.
The browser delete form (`/delete/File:{name}`) and undelete form
(`/undelete/File:{name}`) call these services with the description page's
displayed revision as `base_revid`, and log `file.deleted` / `file.restored`
operation rows. Readers without the deleted-content right see an ordinary 404;
callers with it see the retained version table and a restore link.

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
`core.edit_page`; a version upload creates one only when metadata is supplied.
When a description page already exists and metadata is supplied, its properties
are updated through an ordinary revision instead of the metadata being ignored
(non-empty fields replace; `replace_metadata=True` — the browser version-upload
form, which preloads current values and honours category Remove checkboxes —
makes empty fields/list clear existing values). Extra `properties.file` keys are
preserved. `webui` and the REST upload expose the same fields. `description_page()`, `description_properties()` and the
`file.services.names` resolver are the shared lookup helpers.

Renaming a file requires the dedicated `file.move_file` right plus
`core.edit_page` (and `core.move_page` for the description page); assigning or
revoking `file.move_file` therefore actually controls file moves on every path,
including a plain `move_page` of a File-namespace page. `backfill_file_pages [--user USER] [--dry-run] [--check]` creates missing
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

`PageImage.width`/`height` come from the file record's optional metadata and are
`None` for uploads made before extraction or with Pillow unavailable. The inline
URL is still the original; callers that want a scaled bitmap can use the thumbnail
endpoint. MediaWiki `prop=pageimages` keeps its existing `source` contract in this
release. See [ADR 0053](../../arch/decisions/0053-pageimages-and-citethispage.md)
and [ADR 0069](../../arch/decisions/0069-media-pipeline.md).

`Meta.permissions` declares `upload_file` and `move_file`; Django provides the
built-in `delete_file` and `view_file` permissions. Renames require
`file.move_file` plus the page-move/edit permissions.

## Scope

- `POST /api/v1/files/` accepts multipart `file`, optional `title`,
  `base_revision`, `comment`, `description`, `license`, `author`, `source` and a
  `categories` list. The response includes the description summary.
- `GET /api/v1/files/{id}/` downloads a live file as an attachment subject to the
  site's read policy; `/inline/` serves allowlisted raster images, audio and video
  inline.
- `GET /media/thumb/{id}/{width}/` serves a cached, allowlisted-width thumbnail for
  a readable raster image; without Pillow it redirects to the original inline URL.
- `GET /api/v1/files/{id}/revisions/` returns immutable metadata history.
- `GET /api/v1/files/{id}/revisions/{revision_id}/download` downloads one
  retained version; deleted files require the deleted-content review right.
- `POST /api/v1/files/{id}/move` renames a file and its description page using the
  page-move/edit permissions.
- Uploads are limited by `MAX_FILE_UPLOAD_BYTES` (20 MiB by default); production
  deployments should configure a durable storage backend and an appropriate limit.
