"""Change tag administration serializers (ADR 0034)."""

from __future__ import annotations

from rest_framework import serializers

from apps.core.exceptions import ContentValidationError
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.services.tags import validate_tag_name


class ChangeTagSerializer(serializers.ModelSerializer):
    """A registry row with its current application count.

    List views annotate ``usage_count`` so serializing a page of tags never
    issues a count query per row.
    """

    usage_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = ChangeTag
        fields = [
            "name",
            "display_name",
            "description",
            "active",
            "usage_count",
            "defined_by",
            "defined_by_name",
            "defined_at",
        ]
        read_only_fields = fields


class DefineChangeTagSerializer(serializers.Serializer):
    """Define a new tag or update an existing tag's presentation metadata."""

    name = serializers.CharField(max_length=64)
    display_name = serializers.CharField(
        max_length=255, required=False, allow_blank=True, default=""
    )
    description = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_name(self, value: str) -> str:
        """Validate the MediaWiki-compatible tag slug through the shared helper."""
        try:
            return validate_tag_name(value.strip())
        except ContentValidationError as exc:
            raise serializers.ValidationError(exc.message) from exc


class SetTagActiveSerializer(serializers.Serializer):
    """Activate or deactivate one tag without deleting its history."""

    active = serializers.BooleanField()


class TagRevisionApplicationSerializer(serializers.ModelSerializer):
    """One revision-tag application, shaped for auditors."""

    tag = serializers.CharField(source="tag.name", read_only=True)
    revid = serializers.IntegerField(source="revision_id", read_only=True)
    slug = serializers.CharField(source="revision.slug", read_only=True)
    page_id = serializers.IntegerField(source="revision.page_id", read_only=True)
    page_rev_number = serializers.IntegerField(source="revision.page_rev_number", read_only=True)
    revision_created_at = serializers.DateTimeField(source="revision.created_at", read_only=True)
    revision_deleted = serializers.BooleanField(source="revision.deleted", read_only=True)
    revision_suppressed = serializers.BooleanField(source="revision.suppressed", read_only=True)

    class Meta:
        model = RevisionTag
        fields = [
            "tag",
            "revid",
            "slug",
            "page_id",
            "page_rev_number",
            "revision_created_at",
            "revision_deleted",
            "revision_suppressed",
            "applied_by",
            "applied_by_name",
            "applied_at",
        ]
        read_only_fields = fields
