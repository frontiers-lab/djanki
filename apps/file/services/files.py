"""File upload, versioning, moving and read services."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid

from collections.abc import Sequence
from dataclasses import dataclass

from django.conf import settings
from django.core.files.storage import default_storage
from django.urls import reverse
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils.text import get_valid_filename

from apps.core.constants import ContentModel
from apps.core.exceptions import (
    ContentValidationError,
    InvalidTitle,
    PermissionDenied,
    RevisionStateError,
    TitleConflict,
)
from apps.core.hooks import emit_operation
from apps.core.models.page import Page
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import FILE as FILE_NAMESPACE
from apps.core.permissions import can, can_view_deleted, require
from apps.core.selectors import find_deleted_page
from apps.core.constants import SlotRole
from apps.core.services.content import copy_properties, default_properties
from apps.core.services.moves import move_page
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.rate_limits import check_rate_limit, rate_limits_exempt
from apps.core.services.revisions import get_revision_state
from apps.core.services.results import WriteResult
from apps.core.services.tags import validated_tag_names
from apps.core.titles import normalize_title
from apps.file.exceptions import FileConflict, FileNotFound
from apps.file.models import File, FileRevision
from apps.file.services.description import (
    build_file_properties,
    description_page,
)
from apps.file.services.media import (
    extract_image_metadata,
    is_playable_audio,
    is_playable_video,
    is_raster_image,
)
from apps.file.services.thumbnails import THUMBNAIL_WIDTHS, thumbnail_url


def _file_metadata(uploaded_file: UploadedFile) -> tuple[str, str, int]:
    """Return canonical SHA-1, safe original name and measured size."""
    raw_name = str(uploaded_file.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    original_name = get_valid_filename(raw_name)
    if not original_name:
        raise ContentValidationError("A valid file name is required")
    maximum_size = getattr(settings, "MAX_FILE_UPLOAD_BYTES", 20 * 1024 * 1024)
    digest = hashlib.sha1()
    size = 0
    for chunk in uploaded_file.chunks():
        size += len(chunk)
        if size > maximum_size:
            raise ContentValidationError(f"File exceeds the {maximum_size}-byte upload limit")
        digest.update(chunk)
    uploaded_file.seek(0)
    return digest.hexdigest(), original_name, size


def _merged_categories(existing: object, categories: list[str | dict]) -> list[object]:
    """Return ``categories`` preserving sort-key objects for kept categories.

    Replacing the list from the upload form must not strip an explicit
    ``{title, sort_key}`` entry for a category that stays on the page.
    """
    preserved: dict[str, object] = {}
    if isinstance(existing, list):
        for entry in existing:
            if isinstance(entry, dict) and isinstance(entry.get("title"), str):
                preserved[entry["title"].strip().casefold()] = entry
    return [
        entry if isinstance(entry, dict) else preserved.get(entry.strip().casefold(), entry)
        for entry in categories
    ]


def _update_description_metadata(
    page: Page,
    *,
    author,
    main: str,
    description: str,
    license: str,
    author_text: str,
    source: str,
    categories: list[str | dict] | None,
    replace_metadata: bool,
    full_title: str,
) -> None:
    """Apply upload metadata to an existing description page as one revision.

    Only supplied (non-empty) fields replace existing values, so a version
    upload that sets just a license does not blank the description, unless
    ``replace_metadata`` marks the form values authoritative. Permission,
    protection and ``base_revid`` checks run through :func:`edit_page`.
    """
    revision = page.current_revision
    if revision is None:
        raise RevisionStateError(details={"page_id": page.pk})
    state = get_revision_state(revision)
    properties = copy_properties(state[SlotRole.PROPERTIES].as_json())
    raw_file = properties.get("file")
    file_info = dict(raw_file) if isinstance(raw_file, dict) else {}
    for key, value in (
        ("description", description),
        ("license", license),
        ("author", author_text),
        ("source", source),
    ):
        if value or replace_metadata:
            file_info[key] = value
    properties["file"] = file_info
    if categories or replace_metadata:
        properties["categories"] = _merged_categories(
            properties.get("categories"), categories or []
        )
    if (not main or main == state[SlotRole.MAIN].text) and properties == state[
        SlotRole.PROPERTIES
    ].as_json():
        return
    with rate_limits_exempt():
        edit_page(
            page_id=page.pk,
            author=author,
            base_revid=revision.pk,
            main=main or None,
            properties=properties,
            comment=f"Update description metadata for {full_title}",
        )


def upload_file(
    *,
    uploaded_file: UploadedFile,
    author,
    title: str | None = None,
    base_revision: int | None = None,
    comment: str = "",
    main: str = "",
    description: str = "",
    license: str = "",
    author_text: str = "",
    source: str = "",
    categories: list[str | dict] | None = None,
    replace_metadata: bool = False,
    tags: Sequence[str] | None = None,
    request_ip: str | None = None,
) -> WriteResult[File]:
    """Create or version a file, optionally creating its description page.

    ``description``/``license``/``author_text``/``source``/``categories`` become
    the description page's properties; ``main`` becomes its Markdown body. A new
    file gets an empty description page when the uploader may edit, and a version
    upload creates one only when metadata is supplied. When a description page
    already exists and metadata is supplied, its properties are updated through
    an ordinary revision (non-empty fields replace, ``categories`` replace the
    list, a non-empty ``main`` replaces the body) instead of the metadata being
    silently ignored; an upload with no metadata leaves the page untouched.
    ``replace_metadata`` marks the metadata as authoritative (the browser
    version-upload form preloads it), so empty fields/list clear existing
    values; without it an empty value means "not supplied".
    Uploads write no revision, so ``tags`` are validated
    and recorded on the operation-log details. Each create or version upload
    consumes one ``upload`` rate-limit token; the description page it creates does
    not consume a separate ``edit`` token.
    """
    require(author, "upload")
    check_rate_limit("upload", author, request_ip=request_ip)
    tag_names = validated_tag_names(tags, actor=author)
    sha1, original_name, size = _file_metadata(uploaded_file)
    normalized = normalize_title(title or original_name, FILE_NAMESPACE)
    if normalized.namespace != FILE_NAMESPACE:
        raise InvalidTitle("Files must use the File namespace")
    mime_type = mimetypes.guess_type(original_name)[0] or "application/octet-stream"
    metadata = extract_image_metadata(uploaded_file, mime_type)
    storage_key: str | None = None

    try:
        storage_key = default_storage.save(f"uploads/{uuid.uuid4().hex}", uploaded_file)
        with transaction.atomic():
            file_record = (
                File.objects.select_for_update()
                .filter(
                    namespace=FILE_NAMESPACE,
                    title=normalized.display,
                    is_deleted=False,
                )
                .first()
            )
            is_new = file_record is None
            if file_record is None:
                if base_revision is not None:
                    raise FileConflict("A new file must not include base_revision")
                file_record = File.objects.create(
                    title=normalized.display,
                    namespace=FILE_NAMESPACE,
                    storage_key=storage_key,
                    original_name=original_name,
                    mime_type=mime_type,
                    size=size,
                    width=metadata.width,
                    height=metadata.height,
                    exif=metadata.exif,
                    sha1=sha1,
                    uploaded_by=author,
                    revision_count=1,
                )
                revision_number = 1
            else:
                if base_revision is None or file_record.current_revision_id != base_revision:
                    raise FileConflict(
                        details={
                            "base_revision": base_revision,
                            "current_revision": file_record.current_revision_id,
                        }
                    )
                revision_number = file_record.revision_count + 1
                file_record.storage_key = storage_key
                file_record.original_name = original_name
                file_record.mime_type = mime_type
                file_record.size = size
                file_record.width = metadata.width
                file_record.height = metadata.height
                file_record.exif = metadata.exif
                file_record.sha1 = sha1
                file_record.uploaded_by = author
                file_record.revision_count = revision_number
                file_record.save(
                    update_fields=[
                        "storage_key",
                        "original_name",
                        "mime_type",
                        "size",
                        "width",
                        "height",
                        "exif",
                        "sha1",
                        "uploaded_by",
                        "revision_count",
                    ]
                )

            revision = FileRevision.objects.create(
                file=file_record,
                revision_number=revision_number,
                storage_key=storage_key,
                original_name=original_name,
                mime_type=mime_type,
                size=size,
                width=metadata.width,
                height=metadata.height,
                exif=metadata.exif,
                sha1=sha1,
                uploaded_by=author,
                comment=comment,
            )
            file_record.current_revision = revision
            file_record.save(update_fields=["current_revision"])

            wants_metadata = bool(
                main
                or description
                or license
                or author_text
                or source
                or categories
                or replace_metadata
            )
            existing = description_page(normalized.display)
            if existing is not None and wants_metadata:
                _update_description_metadata(
                    existing,
                    author=author,
                    main=main,
                    description=description,
                    license=license,
                    author_text=author_text,
                    source=source,
                    categories=categories,
                    replace_metadata=replace_metadata,
                    full_title=normalized.full_title,
                )
            elif existing is None:
                occupied = TitleBinding.objects.filter(
                    namespace=FILE_NAMESPACE,
                    normalized_title=normalized.key,
                    released_at__isnull=True,
                ).exists()
                if occupied:
                    if wants_metadata:
                        raise TitleConflict(details={"title": normalized.full_title})
                elif not can(author, "edit"):
                    if wants_metadata:
                        raise PermissionDenied(
                            "You do not have permission to create a description page"
                        )
                elif is_new or wants_metadata:
                    properties = default_properties(normalized.display)
                    properties["categories"] = list(categories or [])
                    properties = build_file_properties(
                        properties,
                        description=description,
                        license=license,
                        author=author_text,
                        source=source,
                    )
                    with rate_limits_exempt():
                        create_page(
                            title=normalized.display,
                            namespace=FILE_NAMESPACE,
                            main_content=main,
                            author=author,
                            properties=properties,
                            content_model=ContentModel.MARKDOWN,
                            comment=f"Description for {normalized.full_title}",
                        )

            emit_operation(
                "file.uploaded",
                target_type="file",
                target_id=file_record.pk,
                actor=author,
                target_title=normalized.full_title,
                reason=comment,
                details={
                    "revision_id": revision.pk,
                    "revision_number": revision_number,
                    "size": size,
                    "sha1": sha1,
                    "tags": tag_names,
                },
            )
            return WriteResult(file_record)
    except IntegrityError as exc:
        if storage_key is not None:
            default_storage.delete(storage_key)
        raise FileConflict(details={"title": normalized.full_title}) from exc
    except Exception:
        if storage_key is not None:
            default_storage.delete(storage_key)
        raise


def move_file(
    *,
    file_id: int,
    new_title: str,
    author,
    reason: str = "",
    request_ip: str | None = None,
) -> WriteResult[File]:
    """Move a file record, moving its description page when one exists.

    Renaming follows page-move semantics, so it requires ``file.move_file``
    (the dedicated file-move right) and ``core.edit_page``. A description page is moved with a redirect left behind;
    the title-change projection renames the ``File`` row inside that transaction.
    A move consumes one ``move`` rate-limit token whether or not the file has a
    description page.
    """
    require(author, "move_file")
    require(author, "edit")
    check_rate_limit("move", author, request_ip=request_ip)
    normalized = normalize_title(new_title, FILE_NAMESPACE)
    if normalized.namespace != FILE_NAMESPACE:
        raise InvalidTitle("Files must remain in the File namespace")
    try:
        with transaction.atomic():
            try:
                file_record = File.objects.get(pk=file_id, is_deleted=False)
            except File.DoesNotExist as exc:
                raise FileNotFound(details={"file_id": file_id}) from exc
            old_title = file_record.title
            page = description_page(old_title)
            if page is not None:
                if page.current_revision_id is None:
                    raise RevisionStateError("The description page has no current revision")
                # Lock order is Page -> File: the title-change projection locks the
                # File row inside move_page. Never take the File lock first here.
                with rate_limits_exempt():
                    move_page(
                        page_id=page.pk,
                        new_title=normalized.display,
                        author=author,
                        base_revid=page.current_revision_id,
                        reason=reason or f"Moved file to {normalized.display}",
                        create_redirect=True,
                    )
                file_record.refresh_from_db()
            else:
                file_record = File.objects.select_for_update().get(pk=file_id, is_deleted=False)
                if (
                    File.objects.filter(
                        namespace=FILE_NAMESPACE,
                        title=normalized.display,
                        is_deleted=False,
                    )
                    .exclude(pk=file_record.pk)
                    .exists()
                ):
                    raise FileConflict(details={"title": normalized.full_title})
                file_record.title = normalized.display
                file_record.save(update_fields=["title"])
            emit_operation(
                "file.moved",
                target_type="file",
                target_id=file_record.pk,
                actor=author,
                target_title=file_record.title,
                reason=reason,
                details={"old_title": old_title, "new_title": file_record.title},
            )
            return WriteResult(file_record)
    except IntegrityError as exc:
        raise FileConflict(details={"title": normalized.full_title}) from exc


def file_for_read(*, file_id: int, user: object) -> File:
    """Return a live file after applying the site's read policy."""
    if not can(user, "read"):
        raise PermissionDenied("You may not read files")
    try:
        return File.objects.select_related("current_revision").get(
            pk=file_id,
            is_deleted=False,
        )
    except File.DoesNotExist as exc:
        raise FileNotFound(details={"file_id": file_id}) from exc


def file_revision_history(file_record: File, *, limit: int | None = None) -> QuerySet[FileRevision]:
    """Return a file's immutable metadata revisions, newest first.

    ``limit`` bounds the queryset for browser listings; the REST history endpoint
    leaves it unset and paginates the full history.
    """
    queryset = file_record.revisions.select_related("uploaded_by").order_by("-revision_number")
    if limit is not None:
        queryset = queryset[:limit]
    return queryset


def file_revision_for_read(*, file_id: int, revision_id: int, user: object) -> FileRevision:
    """Return one revision for download after applying the caller's read policy.

    Live files follow the ordinary read right. A revision of a soft-deleted file
    stays inspectable only for callers who may review deleted content, matching
    how deleted page revisions are hidden from readers.
    """
    if not can(user, "read"):
        raise PermissionDenied("You may not read files")
    revision = (
        FileRevision.objects.select_related("file").filter(pk=revision_id, file_id=file_id).first()
    )
    if revision is None:
        raise FileNotFound(details={"file_id": file_id, "revision_id": revision_id})
    if revision.file.is_deleted and not can_view_deleted(user):
        raise FileNotFound(details={"file_id": file_id, "revision_id": revision_id})
    return revision


def delete_file(
    *,
    file_id: int,
    performer,
    reason: str = "",
    base_revid: int | None = None,
) -> WriteResult[None]:
    """Soft-delete a file and its description page, keeping every revision.

    The binary and its ``FileRevision`` rows are retained so an administrator can
    inspect and restore the upload. The description page is removed through
    :func:`apps.core.services.pages.delete_page`, which applies page protection,
    block and ``core.delete_page`` checks and releases the title bindings. A file
    without a description page only needs the delete right. Reusing
    ``core.delete_page`` avoids seeding a second permission that would change the
    documented group sizes.
    """
    require(performer, "delete")
    with transaction.atomic():
        try:
            snapshot = File.objects.get(pk=file_id)
        except File.DoesNotExist as exc:
            raise FileNotFound(details={"file_id": file_id}) from exc
        if snapshot.is_deleted:
            return WriteResult(None)

        # Match the rename path: acquire the description Page lock before File.
        page = description_page(snapshot.title)
        if page is not None:
            page = Page.objects.select_for_update().filter(pk=page.pk).first()
        try:
            file_record = File.objects.select_for_update().get(pk=file_id)
        except File.DoesNotExist as exc:
            raise FileNotFound(details={"file_id": file_id}) from exc
        if file_record.is_deleted:
            return WriteResult(None)
        current_page = description_page(file_record.title)
        if file_record.title != snapshot.title or current_page != page:
            raise FileConflict(details={"title": file_record.title})
        if page is not None:
            if base_revid is None or page.current_revision_id != base_revid:
                raise FileConflict(
                    details={
                        "base_revision": base_revid,
                        "current_revision": page.current_revision_id,
                    }
                )
            delete_page(
                page_id=page.pk,
                author=performer,
                base_revid=base_revid,
                reason=reason,
            )

        file_record.is_deleted = True
        file_record.save(update_fields=["is_deleted"])
        emit_operation(
            "file.deleted",
            target_type="file",
            target_id=file_record.pk,
            actor=performer,
            target_title=file_record.title,
            reason=reason,
            details={
                "revision_id": file_record.current_revision_id,
                "description_page_id": page.pk if page is not None else None,
            },
        )
    return WriteResult(None)


def restore_file(
    *,
    file_id: int,
    performer,
    reason: str = "",
    base_revid: int | None = None,
) -> WriteResult[File]:
    """Restore a soft-deleted file and, when present, its description page.

    The file title must be free (no other live ``File`` may hold it), and a
    description page is restored through :func:`restore_page`, which rebuilds its
    title and file-usage projections. ``base_revid`` is the description page's
    displayed revision id; it is ignored for a legacy file that never had a page.
    """
    require(performer, "restore")
    try:
        with transaction.atomic():
            try:
                file_record = File.objects.select_for_update().get(pk=file_id)
            except File.DoesNotExist as exc:
                raise FileNotFound(details={"file_id": file_id}) from exc
            if not file_record.is_deleted:
                return WriteResult(file_record)

            if (
                File.objects.filter(
                    namespace=FILE_NAMESPACE,
                    title=file_record.title,
                    is_deleted=False,
                )
                .exclude(pk=file_record.pk)
                .exists()
            ):
                raise FileConflict(details={"title": file_record.title})

            binding = find_deleted_page(file_record.title, FILE_NAMESPACE)
            page = binding.page if binding is not None else None
            if page is not None:
                if base_revid is None or page.current_revision_id != base_revid:
                    raise FileConflict(
                        details={
                            "base_revision": base_revid,
                            "current_revision": page.current_revision_id,
                        }
                    )
                restore_page(
                    page_id=page.pk,
                    author=performer,
                    base_revid=base_revid,
                    reason=reason,
                )

            file_record.is_deleted = False
            file_record.save(update_fields=["is_deleted"])
            emit_operation(
                "file.restored",
                target_type="file",
                target_id=file_record.pk,
                actor=performer,
                target_title=file_record.title,
                reason=reason,
                details={
                    "revision_id": file_record.current_revision_id,
                    "description_page_id": page.pk if page is not None else None,
                },
            )
            return WriteResult(file_record)
    except IntegrityError as exc:
        raise FileConflict(details={"title": file_record.title}) from exc


@dataclass(frozen=True)
class FileRenderMaps:
    """Renderer inputs derived from the file links in one document.

    ``images`` maps written names, normalized display names and primary titles to
    the inline URL, which is also the key set of ``viewer`` (the browser's viewer
    metadata keyed by URL). ``media`` maps the same names to
    their MIME type so the renderer can choose ``<audio>``/``<video>`` markup, and
    ``thumbnails`` maps them to ``{width: url}`` so a numeric width can use the
    scaled endpoint when Pillow is installed.
    """

    images: dict[str, str]
    viewer: dict[str, dict[str, str]]
    media: dict[str, str]
    thumbnails: dict[str, dict[str, str]]


def render_file_maps(text: str) -> FileRenderMaps:
    """Return renderer maps for every file linked in ``text``.

    Names resolve through description-page aliases and redirects. The image map
    includes the written name, the normalized display name and the primary file
    title for each resolved file so the renderer's exact-name lookup succeeds.
    Thumbnail URLs are only offered for allowlisted raster images when Pillow is
    installed; otherwise the renderer keeps the original inline URL.
    """
    from apps.core.exceptions import InvalidTitle
    from apps.core.namespaces import FILE
    from apps.core.services.parser import parse_wikitext
    from apps.core.titles import normalize_title
    from apps.file.services.names import resolve_file_names

    raw_names = list(parse_wikitext(text).images)
    resolved = resolve_file_names(raw_names)
    if not resolved:
        return FileRenderMaps({}, {}, {}, {})
    url_by_key = {
        key: reverse("api-file-inline", kwargs={"file_id": file_record.pk})
        for key, file_record in resolved.items()
    }
    viewer: dict[str, dict[str, str]] = {}
    media_by_key: dict[str, str] = {}
    thumbnails_by_key: dict[str, dict[str, str]] = {}
    for key, file_record in resolved.items():
        inline_url = url_by_key[key]
        viewer[inline_url] = {
            "name": file_record.title,
            "page": reverse("wiki-page", kwargs={"title": f"File:{file_record.title}"}),
            "download": reverse("api-file-download", kwargs={"file_id": file_record.pk}),
        }
        media_by_key[key] = file_record.mime_type
        width_urls: dict[str, str] = {}
        if is_raster_image(file_record.mime_type):
            for width in THUMBNAIL_WIDTHS:
                url = thumbnail_url(file_record, width)
                if url is not None:
                    width_urls[str(width)] = url
        thumbnails_by_key[key] = width_urls
    urls: dict[str, str] = {}
    media: dict[str, str] = {}
    thumbnails: dict[str, dict[str, str]] = {}
    for raw in raw_names:
        try:
            normalized = normalize_title(raw, FILE)
        except InvalidTitle:
            continue
        url = url_by_key.get(normalized.key)
        if url is None:
            continue
        file_record = resolved[normalized.key]
        for name in (raw, normalized.display, file_record.title):
            urls[name] = url
            media[name] = media_by_key[normalized.key]
            thumbnails[name] = thumbnails_by_key[normalized.key]
    return FileRenderMaps(images=urls, viewer=viewer, media=media, thumbnails=thumbnails)


def image_render_maps(text: str) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Return the inline-URL map and media-viewer metadata for linked files.

    The first map is the renderer's ``image_map``: written names, normalized
    display names and primary file titles all point at the same inline URL.
    The second map is keyed by that inline URL and carries what the browser's
    lightbox needs but the rendered ``img`` cannot express: the primary file
    name, its description-page URL and its download URL. Keying by URL lets the
    client match images without re-implementing title normalization.

    This compatibility helper keeps the historical two-value return shape;
    callers that also render thumbnails or media should use
    :func:`render_file_maps`.
    """
    maps = render_file_maps(text)
    return maps.images, maps.viewer


def image_url_map(text: str) -> dict[str, str]:
    """Return file-name to inline-URL mappings for the files linked in ``text``.

    Names resolve through description-page aliases and redirects, and the map
    includes both the written name and the primary file title so the renderer's
    exact-name lookup succeeds either way.
    """
    return render_file_maps(text).images


def playback_kind(file_record: File | None) -> str:
    """Return ``"audio"``, ``"video"`` or ``""`` for a file's playback surface."""
    if file_record is None or file_record.is_deleted:
        return ""
    if is_playable_audio(file_record.mime_type):
        return "audio"
    if is_playable_video(file_record.mime_type):
        return "video"
    return ""
