"""Thumbnail endpoint for allowlisted raster images."""

from __future__ import annotations

from django.core.files.storage import default_storage
from django.http import (
    FileResponse,
    Http404,
    HttpResponseBase,
    HttpResponseForbidden,
    HttpResponseRedirect,
)
from django.urls import reverse

from apps.core.exceptions import PermissionDenied
from apps.file.exceptions import FileNotFound
from apps.file.services import media as media_service
from apps.file.services.files import file_for_read
from apps.file.services.thumbnails import thumbnail, thumbnail_width_allowed


def thumbnail_view(request, file_id: int, width: int) -> HttpResponseBase:
    """Serve one cached thumbnail for a readable raster image.

    The width must be allowlisted and the file must be an allowlisted raster
    image. Read permission is applied through :func:`file_for_read`, so a deleted
    file or a caller behind a closed-read site never receives the bytes. When
    Pillow is unavailable (or generation fails) the endpoint redirects to the
    original inline URL instead of erroring, which keeps rendered pages working
    whether or not the optional dependency is installed.

    The response is cacheable because the storage key is content-addressed by the
    source SHA-1 and width; a new upload always produces a new URL.
    """
    if not thumbnail_width_allowed(width):
        raise Http404
    try:
        file_record = file_for_read(file_id=file_id, user=request.user)
    except FileNotFound as exc:
        raise Http404 from exc
    except PermissionDenied:
        return HttpResponseForbidden("You may not read files")
    if not media_service.is_raster_image(file_record.mime_type):
        raise Http404
    original_url = reverse("api-file-inline", kwargs={"file_id": file_record.pk})
    if not media_service.pillow_available():
        return HttpResponseRedirect(original_url)
    key = thumbnail(file_record, width)
    if key is None:
        return HttpResponseRedirect(original_url)
    content = default_storage.open(key, "rb")
    response = FileResponse(
        content,
        as_attachment=False,
        content_type=file_record.mime_type,
    )
    response["Cache-Control"] = "private, max-age=86400"
    return response
