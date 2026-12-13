"""Optional image metadata extraction and media MIME classification.

Pillow is an optional dependency (the ``images`` project extra). Every helper here
must stay importable without Pillow installed: the import happens lazily inside
:func:`pillow_available` and the extraction path, and any extraction failure is
swallowed so an upload never fails because metadata could not be read.
"""

from __future__ import annotations

import json

from dataclasses import dataclass
from typing import Any

from django.core.files.uploadedfile import UploadedFile

EXIF_MAX_CHARS = 4000
"""Upper bound on the serialized EXIF document stored on a file record."""

EXIF_VALUE_MAX_CHARS = 256
"""Upper bound on one serialized EXIF value."""

INLINE_IMAGE_MIME_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/avif",
    }
)
"""Raster image types that may be served inline and scaled server-side."""

PLAYABLE_AUDIO_MIME_TYPES = frozenset(
    {
        "audio/aac",
        "audio/flac",
        "audio/mp4",
        "audio/mpeg",
        "audio/ogg",
        "audio/wav",
        "audio/webm",
        "audio/x-wav",
    }
)
"""Audio types the browser may play from a ``<audio controls>`` element."""

PLAYABLE_VIDEO_MIME_TYPES = frozenset(
    {
        "video/mp4",
        "video/ogg",
        "video/quicktime",
        "video/webm",
    }
)
"""Video types the browser may play from a ``<video controls>`` element."""

INLINE_MEDIA_MIME_TYPES = (
    INLINE_IMAGE_MIME_TYPES | PLAYABLE_AUDIO_MIME_TYPES | PLAYABLE_VIDEO_MIME_TYPES
)
"""Every type the inline media endpoint may serve without forcing attachment."""


@dataclass(frozen=True)
class ExtractedImageMetadata:
    """Pixel dimensions and bounded EXIF text read from one uploaded image."""

    width: int | None = None
    height: int | None = None
    exif: str = ""


def pillow_available() -> bool:
    """Return whether Pillow can be imported in this process."""
    try:
        import PIL.Image  # noqa: F401
    except ImportError:
        return False
    return True


def is_raster_image(mime_type: str) -> bool:
    """Return whether ``mime_type`` is an allowlisted scalable raster image."""
    return mime_type in INLINE_IMAGE_MIME_TYPES


def is_playable_audio(mime_type: str) -> bool:
    """Return whether ``mime_type`` is an allowlisted audio playback type."""
    return mime_type in PLAYABLE_AUDIO_MIME_TYPES


def is_playable_video(mime_type: str) -> bool:
    """Return whether ``mime_type`` is an allowlisted video playback type."""
    return mime_type in PLAYABLE_VIDEO_MIME_TYPES


def is_inline_media(mime_type: str) -> bool:
    """Return whether the inline media endpoint may serve ``mime_type`` inline."""
    return mime_type in INLINE_MEDIA_MIME_TYPES


def extract_image_metadata(
    uploaded_file: UploadedFile,
    mime_type: str,
) -> ExtractedImageMetadata:
    """Return dimensions and EXIF text for an uploaded raster image.

    The upload stream is rewound on every path. A missing Pillow install, an
    unsupported or corrupt image, or any Pillow/EXIF error yields an empty
    :class:`ExtractedImageMetadata` instead of raising, so callers can always
    continue storing the upload.
    """
    if not is_raster_image(mime_type) or not pillow_available():
        return ExtractedImageMetadata()
    try:
        from PIL import Image

        uploaded_file.seek(0)
        with Image.open(uploaded_file) as image:
            width, height = image.size
            exif = _encode_exif(image)
    except Exception:  # noqa: BLE001 - metadata must never fail an upload
        return ExtractedImageMetadata()
    finally:
        try:
            uploaded_file.seek(0)
        except Exception:  # noqa: BLE001 - a broken stream is handled by storage
            pass
    if width <= 0 or height <= 0:
        return ExtractedImageMetadata()
    return ExtractedImageMetadata(width=int(width), height=int(height), exif=exif)


def _encode_exif(image: Any) -> str:
    """Return a bounded, JSON-encoded copy of ``image``'s EXIF tags.

    Tags outside the size budget are dropped until the document fits
    ``EXIF_MAX_CHARS``. Values that are not JSON-native are stringified, and byte
    values are hex-encoded so the result stays valid JSON.
    """
    try:
        raw = dict(image.getexif())
    except Exception:  # noqa: BLE001 - EXIF is optional metadata
        return ""
    items = [(str(tag), _json_safe(value)) for tag, value in raw.items()]
    while items:
        encoded = json.dumps(dict(items), ensure_ascii=False, sort_keys=True)
        if len(encoded) <= EXIF_MAX_CHARS:
            return encoded
        items.pop()
    return ""


def _json_safe(value: Any) -> Any:
    """Return a JSON-serializable, length-bounded rendering of an EXIF value."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:EXIF_VALUE_MAX_CHARS]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()[:EXIF_VALUE_MAX_CHARS]
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value[:64]]
    return str(value)[:EXIF_VALUE_MAX_CHARS]
