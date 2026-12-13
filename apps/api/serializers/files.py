"""File upload and metadata serializers."""

from rest_framework import serializers

from apps.file.models import File, FileRevision
from apps.file.services.description import description_properties


class FileRevisionSerializer(serializers.ModelSerializer):
    """Immutable metadata for one uploaded content version."""

    class Meta:
        model = FileRevision
        fields = [
            "id",
            "revision_number",
            "original_name",
            "mime_type",
            "size",
            "width",
            "height",
            "sha1",
            "uploaded_by",
            "comment",
            "uploaded_at",
        ]


class FileSerializer(serializers.ModelSerializer):
    """Current file metadata without exposing its storage key."""

    current_revision = serializers.IntegerField(source="current_revision_id", read_only=True)
    description = serializers.SerializerMethodField()
    license = serializers.SerializerMethodField()
    categories = serializers.SerializerMethodField()

    class Meta:
        model = File
        fields = [
            "id",
            "title",
            "namespace",
            "original_name",
            "mime_type",
            "size",
            "width",
            "height",
            "sha1",
            "revision_count",
            "current_revision",
            "uploaded_by",
            "is_deleted",
            "created_at",
            "description",
            "license",
            "categories",
        ]

    def _properties(self, obj: File) -> dict:
        """Return the description properties once per file per serializer."""
        cache = getattr(self, "_description_cache", None)
        if cache is None:
            cache = {}
            self._description_cache = cache
        if obj.pk not in cache:
            cache[obj.pk] = description_properties(obj)
        return cache[obj.pk]

    def get_description(self, obj: File) -> str:
        """Return the file's short description."""
        raw = self._properties(obj).get("file")
        return raw.get("description", "") if isinstance(raw, dict) else ""

    def get_license(self, obj: File) -> str:
        """Return the file's license identifier."""
        raw = self._properties(obj).get("file")
        return raw.get("license", "") if isinstance(raw, dict) else ""

    def get_categories(self, obj: File) -> list[str]:
        """Return the file's categories."""
        raw = self._properties(obj).get("categories")
        return raw if isinstance(raw, list) else []


class FileUploadSerializer(serializers.Serializer):
    """Multipart file upload input."""

    file = serializers.FileField()
    title = serializers.CharField(required=False, max_length=255)
    base_revision = serializers.IntegerField(required=False, min_value=1)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    description = serializers.CharField(
        required=False, allow_blank=True, default="", max_length=500
    )
    license = serializers.CharField(required=False, allow_blank=True, default="", max_length=100)
    author = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)
    # ``source`` is a legitimate input field name, but django-stubs also treats it
    # as DRF's ``Field.source`` attribute.
    source = serializers.CharField(  # type: ignore[assignment]
        required=False, allow_blank=True, default="", max_length=255
    )
    categories = serializers.ListField(
        child=serializers.CharField(max_length=255),
        required=False,
        default=list,
    )


class MoveFileSerializer(serializers.Serializer):
    """Input for changing a file's title."""

    new_title = serializers.CharField(max_length=255)
