# ADR 0069 — Media pipeline: dimensions, thumbnails and playback

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0011](0011-projection-registry-and-parser-boundary.md),
  [ADR 0014](0014-replaceable-components-and-language-neutrality.md),
  [ADR 0021](0021-file-description-pages.md),
  [ADR 0053](0053-pageimages-and-citethispage.md)

## Context

Djanki stored uploaded bytes and metadata but no pixel dimensions, EXIF, scaled
variants or media playback. `prop=pageimages` and the browser page image therefore
had to use the original upload for every "thumbnail", and audio/video files could
only be downloaded. The parser's `image_map` mapped a file name to one URL, so a
numeric `NNpx` size only changed the `img` attribute; the browser still fetched
the full-size bitmap. MediaWiki's `[[File:Song.mp3]]` and `[[File:Clip.mp4]]`
expect a player, not an `img`.

Pillow would provide dimensions, EXIF and resizing, but adding it as a required
dependency changes every deployment and test environment. Djanki also supports a
swappable Rust renderer whose request contract carries only the image map.

## Decision

### Optional metadata (Pillow is optional)

`file.File` and `file.FileRevision` gain nullable `width`/`height` and a bounded
`exif` text column (`max_length=4000`). `file.services.media.extract_image_metadata()`
reads them at upload time when the uploaded MIME type is an allowlisted raster
type and Pillow can be imported. The import is lazy and every Pillow/EXIF error is
swallowed, so an upload always succeeds. EXIF is serialized to JSON with each value
bounded, and tags are dropped until the document fits the column; no raw EXIF bytes
reach the database. File records and immutable revisions keep separate copies, so a
version's dimensions and EXIF are historical facts.

Pillow is exposed as the optional `images` extra (`uv sync --extra images`). It is
not in the required dependencies or the `dev` extra; tests that need real image
bytes call `pytest.importorskip("PIL.Image")`, and every fallback path is tested
without it.

### Thumbnail service and endpoint

`file.services.thumbnails.thumbnail(file_record, width)` generates a variant with
Pillow on first request and caches it through Django's default storage with a
content-addressed key:

```
thumbnails/<source-sha1>-<width>.<ext>
```

- Widths are allowlisted to `120, 240, 320, 640, 800, 1024`.
- Only the allowlisted raster MIME types (`image/png`, `image/jpeg`, `image/gif`,
  `image/webp`, `image/avif`) are scaled.
- A width at or above a known original width returns `None`; the original is
  already the best representation.
- Because the key includes the SHA-1, a new upload never reuses stale bytes and no
  invalidation hook or projection is needed. Equivalent content shares a variant.
- When Pillow is unavailable or generation fails, `thumbnail()` and
  `thumbnail_url()` return `None` and callers keep the original URL.

`GET /media/thumb/<file_id>/<width>/` (route name `file-thumbnail`) serves a
variant. It applies `file_for_read()` (the site read policy and file-deletion
rules), rejects non-allowlisted widths and non-raster MIME types with `404`, and
returns `403` when the read right is denied. It responds with the original raster
MIME type, `Cache-Control: private, max-age=86400`, and no attachment disposition.
Without Pillow it redirects to the original inline URL instead of failing.

Cache cleanup is manual in this release: deleting `MEDIA_ROOT/thumbnails/` is
always safe because every variant is regenerable. Variants of deleted files are
orphaned until then; a future maintenance command can sweep keys whose SHA-1 no
longer has a live file. Do not delete individual variants without checking for
other files that share the same SHA-1.

### Renderer sizing and playback

Callers pass two optional renderer hints in addition to `image_map`:

- `thumbnail_map`: `{file name: {width: url}}` (file service builds every
  allowlisted width that is smaller than a known original).
- `media_map`: `{file name: MIME type}` for linked files.

The Python render-v1 renderer:

- uses `thumbnail_map[name][width]` for a numeric `NNpx` when the map has that
  width, otherwise the original inline URL, while still emitting the `width`
  attribute;
- renders a mapped allowlisted `audio/*` or `video/*` file as
  `<audio controls src="…">name</audio>` or `<video controls src="…">name</video>`
  instead of an `img`.

Both maps default to empty, so the render-v1 contract and every existing fixture
are unchanged when they are absent. The Rust renderer receives only `images` and
`interwiki` in the service request and therefore keeps the original URL and image
markup; the remote adapter accepts the hints and deliberately ignores them. This is
documented in `docs/apps/parser/index.md`. A future render-v2 contract can carry
the maps explicitly.

### Media playback

The inline media endpoint now serves allowlisted audio and video types with their
declared MIME type and no attachment disposition, in addition to raster images.
Everything else keeps `application/octet-stream` and `Content-Disposition:
attachment`, so active content cannot become a document. The file page renders an
`<audio>`/`<video controls>` player for those types; wikitext and Markdown file
links render the same markup through `media_map`. TimedText/captions are out of
scope.

## Consequences

- Uploads stay dependency-free; installing `images` adds dimensions, EXIF,
  thumbnails and the rendered thumbnail URLs without a migration or configuration
  switch.
- Reads never scale images synchronously on a cache miss for a page render: the
  renderer only emits the thumbnail URL, and the endpoint generates on first
  request. A slow first thumbnail request affects only that image.
- Thumbnail keys are content-addressed, so re-uploading identical bytes at the same
  width reuses the variant and a changed upload always gets a new URL.
- `PageImage.width`/`height` now carry the stored dimensions when available, so the
  REST `page_image` object and `prop=pageimages` clients can reserve layout space.
  MediaWiki `prop=pageimages` keeps its existing thumbnail contract in this change.
- Without Pillow, all new fields stay empty and every URL falls back to the
  original; nothing in the read path raises.
- Rust-rendered pages keep the original image URL and never receive media markup
  until the render contract grows the corresponding maps.

## Rejected alternatives

- **Require Pillow.** It would change every deployment and the CI matrix for a
  feature that should degrade to the original URL.
- **Store thumbnails as `FileRevision` rows.** A variant is derived from immutable
  bytes and a width; a content-addressed blob needs no database row, projection or
  rebuild command.
- **Key the cache by file id.** Replacing a file would leave stale bytes under the
  same key and require deletion on upload.
- **Add the thumbnail/media maps to the Rust render request now.** That changes
  render-v1 for every implementation and fixture; the Python renderer can apply the
  hints while the remote contract stays stable.
- **Serve audio/video through the attachment endpoint.** Browsers will not play an
  `attachment` response; a separate allowlist keeps active types out.
