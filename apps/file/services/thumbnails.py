"""Server-side raster thumbnails with a content-addressed cache.

Generated variants live under ``MEDIA_ROOT/thumbnails`` (through the configured
default storage backend) with names derived from the source SHA-1 and the
requested width. Because the key is content-addressed, a new upload always gets a
new cache key and no invalidation step is needed. Orphaned variants for deleted
files can be removed by deleting the ``thumbnails/`` prefix; identical content
shares the same variant.

Pillow is optional (the ``images`` project extra). When it is unavailable,
:func:`thumbnail` and :func:`thumbnail_url` return ``None`` and callers fall back
to the original file URL.
"""

from __future__ import annotations

from io import BytesIO
from typing import Any

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.urls import reverse

from apps.file.models import File
from apps.file.services import media as media_service

THUMBNAIL_WIDTHS = (120, 240, 320, 640, 800, 1024)
"""Widths (in pixels) the thumbnail endpoint accepts."""

_FORMATS: dict[str, tuple[str, str]] = {
    "image/png": ("PNG", "png"),
    "image/jpeg": ("JPEG", "jpg"),
    "image/gif": ("GIF", "gif"),
    "image/webp": ("WEBP", "webp"),
    "image/avif": ("AVIF", "avif"),
}
"""Allowlisted raster MIME type to ``(Pillow save format, file extension)``."""


def thumbnail_width_allowed(width: int) -> bool:
    """Return whether ``width`` is one of the allowlisted thumbnail widths."""
    return width in THUMBNAIL_WIDTHS


def thumbnail_storage_key(file_record: File, width: int) -> str:
    """Return the content-addressed storage key for one thumbnail variant."""
    _, extension = _FORMATS[file_record.mime_type]
    return f"thumbnails/{file_record.sha1}-{width}.{extension}"


def thumbnail(file_record: File, width: int) -> str | None:
    """Return a cached thumbnail's storage key, generating it when needed.

    Returns ``None`` when Pillow is unavailable, the width is not allowlisted, the
    file is not an allowlisted raster image, the requested width is not smaller
    than a known original, or generation fails. The original upload is never
    modified and every failure leaves no partial variant behind.
    """
    if not thumbnail_width_allowed(width) or not media_service.is_raster_image(
        file_record.mime_type
    ):
        return None
    if not media_service.pillow_available() or file_record.is_deleted:
        return None
    if file_record.width is not None and width >= file_record.width:
        return None
    key = thumbnail_storage_key(file_record, width)
    if default_storage.exists(key):
        return key
    try:
        from PIL import Image

        with default_storage.open(file_record.storage_key, "rb") as source:
            with Image.open(source) as image:
                image.load()
                original_width, original_height = image.size
                if original_width <= 0 or original_height <= 0:
                    return None
                if original_width <= width:
                    # The original is already at most the requested size; never
                    # upscale and let the caller keep the original URL.
                    return None
                ratio = width / original_width
                target = (width, max(1, round(original_height * ratio)))
                resample = getattr(Image, "Resampling", Image).LANCZOS
                resized = image.resize(target, resample)
                save_format, _ = _FORMATS[file_record.mime_type]
                resized = _prepare_mode(resized, save_format)
                buffer = BytesIO()
                resized.save(buffer, format=save_format, **_save_options(save_format))
        saved_key = default_storage.save(key, ContentFile(buffer.getvalue()))
        # A concurrent request may have written the same content-addressed key
        # first; prefer the stable key so the cache never accumulates variants.
        return key if default_storage.exists(key) else saved_key
    except Exception:  # noqa: BLE001 - thumbnails are best-effort
        return None


def thumbnail_url(file_record: File, width: int) -> str | None:
    """Return the thumbnail endpoint URL, or ``None`` to keep the original URL.

    The URL is only offered when Pillow is available, the file is an allowlisted
    raster image and the width is allowlisted. When the original width is known
    and the requested width is not smaller, the original is already the best
    representation, so no thumbnail URL is returned.
    """
    if not thumbnail_width_allowed(width) or not media_service.is_raster_image(
        file_record.mime_type
    ):
        return None
    if not media_service.pillow_available() or file_record.is_deleted:
        return None
    if file_record.width is not None and width >= file_record.width:
        return None
    return reverse("file-thumbnail", kwargs={"file_id": file_record.pk, "width": width})


def _prepare_mode(image: Any, save_format: str) -> Any:
    """Convert an image mode to one the target save format supports."""
    if save_format == "JPEG":
        if image.mode not in ("RGB", "L"):
            return image.convert("RGB")
    elif save_format in ("PNG", "WEBP"):
        if image.mode != "P" and image.mode not in ("RGB", "RGBA", "L"):
            return image.convert("RGBA")
    elif save_format == "AVIF":
        if image.mode not in ("RGB", "RGBA"):
            return image.convert("RGB")
    return image


def _save_options(save_format: str) -> dict[str, Any]:
    """Return conservative encoder options for one output format."""
    if save_format in ("JPEG", "WEBP"):
        return {"quality": 82, "optimize": True}
    return {"optimize": True}
