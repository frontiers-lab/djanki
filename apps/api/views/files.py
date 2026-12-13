"""File upload, history and download API views."""

from django.core.files.storage import default_storage
from django.http import FileResponse
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers.files import (
    FileRevisionSerializer,
    FileSerializer,
    FileUploadSerializer,
    MoveFileSerializer,
)
from apps.file.services.files import (
    file_for_read,
    file_revision_for_read,
    file_revision_history,
    move_file,
    upload_file,
)
from apps.file.services.media import (
    INLINE_IMAGE_MIME_TYPES,
    INLINE_MEDIA_MIME_TYPES,
)
from apps.user.network import client_ip


class FileUploadView(APIView):
    """Create a file or upload a new version of an existing title."""

    serializer_class = FileUploadSerializer

    @extend_schema(
        operation_id="api_file_upload", request=FileUploadSerializer, responses=FileSerializer
    )
    def post(self, request):
        """Store an uploaded file and return its current metadata."""
        serializer = FileUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        file_record = upload_file(
            uploaded_file=data["file"],
            author=request.user,
            title=data.get("title"),
            base_revision=data.get("base_revision"),
            comment=data.get("comment", ""),
            description=data.get("description", ""),
            license=data.get("license", ""),
            author_text=data.get("author", ""),
            source=data.get("source", ""),
            categories=data.get("categories", []),
            request_ip=client_ip(request._request),
        ).value
        return Response(FileSerializer(file_record).data, status=status.HTTP_201_CREATED)


SAFE_INLINE_IMAGE_MIME_TYPES = INLINE_IMAGE_MIME_TYPES


class FileDownloadView(APIView):
    """Download a live file as an attachment."""

    def get(self, request, file_id: int):
        """Stream a file without interpreting its content inline."""
        file_record = file_for_read(file_id=file_id, user=request.user)
        content = default_storage.open(file_record.storage_key, "rb")
        return FileResponse(
            content,
            as_attachment=True,
            filename=file_record.original_name,
            content_type="application/octet-stream",
        )


class FileInlineMediaView(APIView):
    """Serve allowlisted raster images and playable media inline under ``nosniff``."""

    def get(self, request, file_id: int):
        """Stream allowlisted media inline; force attachment for all other types.

        Images, audio and video in the service allowlists are served with their
        declared MIME type so ``<img>``, ``<audio>`` and ``<video>`` can consume
        them. Everything else keeps the attachment disposition.
        """
        file_record = file_for_read(file_id=file_id, user=request.user)
        content = default_storage.open(file_record.storage_key, "rb")
        if file_record.mime_type in INLINE_MEDIA_MIME_TYPES:
            return FileResponse(
                content,
                as_attachment=False,
                filename=file_record.original_name,
                content_type=file_record.mime_type,
            )
        return FileResponse(
            content,
            as_attachment=True,
            filename=file_record.original_name,
            content_type="application/octet-stream",
        )


class FileRevisionHistoryView(APIView):
    """Return a file's immutable metadata history."""

    serializer_class = FileRevisionSerializer

    def get(self, request, file_id: int):
        """Return paginated file revision metadata."""
        file_record = file_for_read(file_id=file_id, user=request.user)
        paginator = PageNumberPagination()
        revisions = paginator.paginate_queryset(
            file_revision_history(file_record), request, view=self
        )
        return paginator.get_paginated_response(FileRevisionSerializer(revisions, many=True).data)


class FileRevisionDownloadView(APIView):
    """Download one historical upload version as an attachment."""

    def get(self, request, file_id: int, revision_id: int):
        """Stream a revision's stored bytes to a reader who may inspect it."""
        revision = file_revision_for_read(
            file_id=file_id,
            revision_id=revision_id,
            user=request.user,
        )
        content = default_storage.open(revision.storage_key, "rb")
        return FileResponse(
            content,
            as_attachment=True,
            filename=revision.original_name,
            content_type="application/octet-stream",
        )


class FileMoveView(APIView):
    """Move a file record to another File-namespace title."""

    serializer_class = MoveFileSerializer

    def post(self, request, file_id: int):
        """Change a file's title using the permission-checked service."""
        serializer = MoveFileSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        file_record = move_file(
            file_id=file_id,
            new_title=serializer.validated_data["new_title"],
            author=request.user,
            request_ip=client_ip(request._request),
        ).value
        return Response(FileSerializer(file_record).data)
