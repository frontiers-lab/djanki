"""Page API serializers."""

from rest_framework import serializers

from apps.core.constants import MAIN_CONTENT_MODELS, ContentModel
from apps.core.models.page import Page
from apps.core.models.protection import PageProtection
from apps.core.permissions import can
from apps.core.selectors import watcher_count
from apps.file.services.page_images import representative_image

from .revisions import RevisionBriefSerializer


class ProtectionSerializer(serializers.ModelSerializer):
    """An active structured page protection."""

    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = PageProtection
        fields = [
            "id",
            "action",
            "level",
            "cascade",
            "expires_at",
            "set_by",
            "set_by_name",
            "set_at",
            "reason",
            "is_active",
        ]


class PageSerializer(serializers.ModelSerializer):
    """Page metadata and current revision summary."""

    title = serializers.CharField(source="primary_title", read_only=True)
    title_key = serializers.CharField(source="canonical_title_key", read_only=True)
    current_revision = RevisionBriefSerializer(read_only=True)
    is_redirect = serializers.BooleanField(read_only=True)
    redirect_target = serializers.IntegerField(source="redirect_target_id", read_only=True)
    protection = serializers.SerializerMethodField()
    protections = serializers.SerializerMethodField()
    categories = serializers.SerializerMethodField()
    page_image = serializers.SerializerMethodField()
    watchers = serializers.SerializerMethodField()

    class Meta:
        model = Page
        fields = [
            "id",
            "namespace",
            "title",
            "title_key",
            "is_redirect",
            "redirect_target",
            "protection",
            "protections",
            "categories",
            "page_image",
            "watchers",
            "is_deleted",
            "is_suppressed",
            "current_revision",
            "revision_count",
            "created_at",
            "updated_at",
        ]

    def get_protection(self, obj) -> dict:
        """Return a simple ``action -> level`` map for active protections."""
        return {
            protection.action: protection.level
            for protection in obj.protections.all()
            if protection.is_active
        }

    def get_protections(self, obj) -> list:
        """Return full active protection rows."""
        active = [protection for protection in obj.protections.all() if protection.is_active]
        return list(ProtectionSerializer(active, many=True).data)

    def get_categories(self, obj) -> list:
        """Return the page's active, reader-visible category titles.

        Server-managed tracking categories (``CategoryBinding.is_tracking``) are
        excluded so the REST payload matches the web footer and MediaWiki's
        default ``prop=categories`` output. Uses ``.all()`` so a prefetched
        relation serves the request from cache; ``.filter()`` would bypass the
        prefetch and query per page.
        """
        return [
            binding.full_title
            for binding in obj.category_bindings.all()
            if binding.is_active and not binding.is_tracking
        ]

    def get_page_image(self, obj) -> dict | None:
        """Return the page's representative image, or ``None``.

        The field is computed only when the view opts in with
        ``include_page_image`` in the serializer context. List responses skip it
        so the page list keeps its constant query budget; detail responses set the
        flag and pay for one parse plus a constant number of lookups.
        """
        if not self.context.get("include_page_image"):
            return None
        request = self.context.get("request")
        if request is None:
            return None
        image = representative_image(obj, request.user)
        if image is None:
            return None
        payload: dict[str, object] = {"title": image.title, "url": image.url}
        if image.width is not None:
            payload["width"] = image.width
        if image.height is not None:
            payload["height"] = image.height
        return payload

    def get_watchers(self, obj) -> int | None:
        """Return the page's unexpired watcher count, or ``None`` when skipped.

        Like ``page_image`` this is opt-in per view: the detail endpoint sets
        ``include_watchers`` and pays one count query, while list responses keep
        their constant query budget and report ``null``. Counts never reveal
        watcher identities, and the read check keeps the number off pages the
        caller may not read.
        """
        if not self.context.get("include_watchers"):
            return None
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        if viewer is not None and not can(viewer, "read", obj):
            return None
        return watcher_count(obj)


class WatchPageSerializer(serializers.Serializer):
    """Input for adding a page to the caller's watchlist.

    ``expires_at`` is an ISO-8601 timestamp; ``null`` or an absent value means the
    watch never expires.
    """

    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)


class WatchedPageSerializer(PageSerializer):
    """A page row on the caller's watchlist, including its watch expiry."""

    expires_at = serializers.DateTimeField(
        source="watch_expires_at", read_only=True, allow_null=True
    )

    class Meta(PageSerializer.Meta):
        fields = [*PageSerializer.Meta.fields, "expires_at"]


class AdditionalSlotSerializer(serializers.Serializer):
    """Input for a named, non-core revision slot."""

    content_model = serializers.CharField(max_length=32)
    content = serializers.JSONField()


class TagNameListField(serializers.ListField):
    """A list of change tag names shared by the page write serializers."""

    child = serializers.CharField(max_length=64)

    def __init__(self, **kwargs):
        """Default to optional and allow an empty list."""
        kwargs.setdefault("required", False)
        kwargs.setdefault("allow_empty", True)
        super().__init__(**kwargs)


class CreatePageSerializer(serializers.Serializer):
    """Input for creating a page and its first revision."""

    title = serializers.CharField(max_length=255)
    namespace = serializers.IntegerField(required=False, default=0)
    main = serializers.CharField(allow_blank=True)
    content_model = serializers.ChoiceField(
        choices=MAIN_CONTENT_MODELS,
        required=False,
        default=str(ContentModel.MARKDOWN),
    )
    properties = serializers.JSONField(required=False)
    additional_slots = serializers.DictField(
        child=AdditionalSlotSerializer(),
        required=False,
        default=dict,
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    tags = TagNameListField()


class EditPageSerializer(serializers.Serializer):
    """Input for creating a new revision."""

    base_revid = serializers.IntegerField()
    main = serializers.CharField(required=False, allow_blank=True)
    content_model = serializers.ChoiceField(
        choices=MAIN_CONTENT_MODELS,
        required=False,
    )
    properties = serializers.JSONField(required=False)
    additional_slots = serializers.DictField(
        child=AdditionalSlotSerializer(),
        required=False,
    )
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    minor = serializers.BooleanField(required=False, default=False)
    bot = serializers.BooleanField(required=False, default=False)
    tags = TagNameListField()

    def validate(self, attrs):
        """Require at least one changed slot."""
        if not any(key in attrs for key in ("main", "properties", "additional_slots")):
            raise serializers.ValidationError("Provide main, properties, or additional_slots")
        return attrs


class DeletePageSerializer(serializers.Serializer):
    """Input for soft-deleting a page."""

    base_revid = serializers.IntegerField()
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    tags = TagNameListField()


class RestorePageSerializer(serializers.Serializer):
    """Input for restoring a page."""

    base_revid = serializers.IntegerField()
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    tags = TagNameListField()


class MovePageSerializer(serializers.Serializer):
    """Input for renaming or swapping a page title."""

    base_revid = serializers.IntegerField()
    new_title = serializers.CharField(max_length=255)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    create_redirect = serializers.BooleanField(required=False, default=True)
    conflict_policy = serializers.ChoiceField(
        choices=["fail", "swap"], required=False, default="fail"
    )
    tags = TagNameListField()


class ProtectPageSerializer(serializers.Serializer):
    """Input for setting page protection."""

    base_revid = serializers.IntegerField()
    protection = serializers.JSONField()
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    cascade = serializers.BooleanField(required=False, default=False)
    tags = TagNameListField()


class RollbackPageSerializer(serializers.Serializer):
    """Input for rolling back one user's most recent consecutive edits.

    Exactly one of ``user_id`` (account id) or ``user`` (username) identifies the
    target. A blank ``summary`` uses the generated standard rollback summary.
    """

    base_revid = serializers.IntegerField()
    user_id = serializers.IntegerField(required=False, min_value=1)
    user = serializers.CharField(required=False, allow_blank=True, default="")
    summary = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        """Require exactly one target identifier."""
        user_id = attrs.get("user_id")
        username = (attrs.get("user") or "").strip()
        if user_id is None and not username:
            raise serializers.ValidationError(
                {"user": "Provide user_id or user to identify the rollback target"}
            )
        if user_id is not None and username:
            raise serializers.ValidationError({"user": "Provide only one of user_id or user"})
        return attrs


class NukePageSerializer(serializers.Serializer):
    """Input for a Nuke preview or mass-deletion run.

    ``dry_run`` defaults to true so a caller must opt in to deletion. Omitting
    ``page_ids`` selects every deletable preview match; an explicit list narrows
    the run to those page ids.
    """

    pattern = serializers.CharField(max_length=255)
    namespace = serializers.IntegerField(required=False, default=0)
    limit = serializers.IntegerField(required=False, min_value=1)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=500, default="")
    dry_run = serializers.BooleanField(required=False, default=True)
    page_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        allow_empty=True,
    )
