"""Revision and slot serializers."""

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.core.constants import SlotRole
from apps.core.exceptions import RevisionStateError
from apps.core.models.revision import Revision


def serialize_slots(revision) -> dict:
    """Return a revision's slot map, JSON parsed for JSON models, raw text otherwise."""
    slots: dict = {}
    for slot in revision.slots.select_related("content"):
        content = slot.content
        slots[slot.role] = {
            "content_model": content.content_model,
            "content": content.as_json() if content.is_json else content.text,
        }
    return slots


class SuppressRevisionSerializer(serializers.Serializer):
    """Input for setting or clearing a revision's suppression flag."""

    suppressed = serializers.BooleanField()
    reason = serializers.CharField(required=False, allow_blank=True, default="")


class RevisionBriefSerializer(serializers.ModelSerializer):
    """Summary of a revision without its content."""

    revid = serializers.IntegerField(source="id", read_only=True)
    slug = serializers.CharField(read_only=True)
    parent_revid = serializers.IntegerField(
        source="parent_revision_id", read_only=True, allow_null=True
    )
    author = serializers.CharField(source="author_name", read_only=True)
    tags = serializers.SerializerMethodField()

    class Meta:
        model = Revision
        fields = [
            "revid",
            "slug",
            "page_id",
            "page_rev_number",
            "parent_revid",
            "author",
            "comment",
            "created_at",
            "minor",
            "bot",
            "deleted",
            "suppressed",
            "patrolled",
            "tags",
        ]

    def get_tags(self, obj) -> list[str]:
        """Return applied tag names; prefetch ``revision_tags__tag`` in list views."""
        return [revision_tag.tag.name for revision_tag in obj.revision_tags.all()]


class RevisionSerializer(RevisionBriefSerializer):
    """A revision including its full slot map."""

    slots = serializers.SerializerMethodField()
    size = serializers.SerializerMethodField()
    sha1 = serializers.SerializerMethodField()

    class Meta(RevisionBriefSerializer.Meta):
        fields = RevisionBriefSerializer.Meta.fields + ["size", "sha1", "slots"]

    def _main_content(self, obj):
        """Return the main slot content, caching the lookup for metadata fields."""
        cache_attribute = "_api_main_content"
        if hasattr(obj, cache_attribute):
            return getattr(obj, cache_attribute)
        try:
            content = obj.slots.select_related("content").get(role=SlotRole.MAIN).content
        except obj.slots.model.DoesNotExist as exc:
            raise RevisionStateError("The revision has no main slot") from exc
        setattr(obj, cache_attribute, content)
        return content

    def get_size(self, obj) -> int:
        """Return the UTF-8 byte size of the main slot."""
        return self._main_content(obj).size

    def get_sha1(self, obj) -> str:
        """Return the content-addressed SHA-1 digest of the main slot."""
        return self._main_content(obj).sha1

    @extend_schema_field(serializers.DictField(child=serializers.DictField()))
    def get_slots(self, obj):
        """Return each slot's content, parsed for JSON and raw for text."""
        return serialize_slots(obj)
