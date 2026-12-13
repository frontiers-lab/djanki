"""Serializers for user profiles, preferences and group rights."""

from __future__ import annotations

from rest_framework import serializers

from apps.user.services.preferences import update_preferences


class UserDetailSerializer(serializers.Serializer):
    """Public profile fields for one account."""

    id = serializers.IntegerField(source="pk", read_only=True)
    username = serializers.CharField(read_only=True)
    real_name = serializers.CharField(read_only=True)
    groups = serializers.SerializerMethodField()
    edit_count = serializers.SerializerMethodField()
    registration = serializers.DateTimeField(source="date_joined", read_only=True)
    blocked = serializers.BooleanField(source="is_currently_blocked", read_only=True)
    active = serializers.BooleanField(source="is_active", read_only=True)
    email = serializers.SerializerMethodField()

    def get_groups(self, obj) -> list[str]:
        """Return the account's current group names."""
        return list(obj.groups.order_by("name").values_list("name", flat=True))

    def get_edit_count(self, obj) -> int:
        """Return the number of non-deleted revisions by the account."""
        from apps.core.models.revision import Revision

        return Revision.objects.filter(author=obj, deleted=False).count()

    def get_email(self, obj) -> str:
        """Return the address only to the account owner or a rights manager."""
        request = self.context.get("request")
        viewer = getattr(request, "user", None)
        if viewer is not None and (
            viewer.pk == obj.pk or viewer.has_perm("user.change_user_rights")
        ):
            return obj.email
        return ""


class UserRightsSerializer(serializers.Serializer):
    """Current groups, grants and permissions for one account."""

    user_id = serializers.IntegerField(read_only=True)
    username = serializers.CharField(read_only=True)
    groups = serializers.ListField(child=serializers.CharField(), read_only=True)
    implicit_groups = serializers.ListField(child=serializers.CharField(), read_only=True)
    grants = serializers.DictField(read_only=True)
    permissions = serializers.ListField(child=serializers.CharField(), read_only=True)
    assignable_groups = serializers.SerializerMethodField()

    def get_assignable_groups(self, obj) -> list[dict]:
        """Return the group options an administrator may assign."""
        from apps.user.services.rights import assignable_group_options

        return assignable_group_options()


class UserRightsChangeSerializer(serializers.Serializer):
    """Input for adding and removing groups."""

    add = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    remove = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    reason = serializers.CharField(required=False, allow_blank=True, default="", max_length=255)
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)

    def validate(self, attrs):
        """Reject overlapping additions and removals."""
        overlap = set(attrs.get("add", ())) & set(attrs.get("remove", ()))
        if overlap:
            raise serializers.ValidationError(
                {"add": "A group cannot be added and removed at the same time."}
            )
        return attrs


class UserPreferencesSerializer(serializers.Serializer):
    """Editable preferences for the calling account."""

    language = serializers.CharField(required=False, allow_blank=True, max_length=16)
    timezone = serializers.CharField(required=False, allow_blank=True, max_length=64)
    signature = serializers.CharField(required=False, allow_blank=True, max_length=255)
    email_allow = serializers.BooleanField(required=False)
    email_allow_new_users = serializers.BooleanField(required=False)
    watch_on_edit = serializers.BooleanField(required=False)
    watch_on_create = serializers.BooleanField(required=False)
    watchlist_days = serializers.IntegerField(required=False, min_value=1, max_value=3650)
    watchlist_limit = serializers.IntegerField(required=False, min_value=1, max_value=500)
    watchlist_hide_minor = serializers.BooleanField(required=False)
    watchlist_hide_bots = serializers.BooleanField(required=False)
    watchlist_email = serializers.BooleanField(required=False)
    rc_days = serializers.IntegerField(required=False, min_value=1, max_value=3650)
    rc_limit = serializers.IntegerField(required=False, min_value=1, max_value=500)
    rc_hide_minor = serializers.BooleanField(required=False)
    rc_hide_bots = serializers.BooleanField(required=False)
    rc_hide_anons = serializers.BooleanField(required=False)
    rc_hide_patrolled = serializers.BooleanField(required=False)
    rc_hide_myself = serializers.BooleanField(required=False)
    rc_last_visit = serializers.DateTimeField(read_only=True, allow_null=True)

    def to_representation(self, instance):
        """Render the preference row."""
        return {field: getattr(instance, field) for field in self.fields.keys()}

    def update(self, instance, validated_data):
        """Persist the supplied fields through the preferences service."""
        return update_preferences(instance.user, **validated_data)


class GroupSerializer(serializers.Serializer):
    """One group and the permissions it carries."""

    name = serializers.CharField()
    label = serializers.CharField()  # type: ignore[assignment]
    description = serializers.CharField()
    implicit = serializers.BooleanField()
    members = serializers.IntegerField()
    permissions = serializers.ListField(child=serializers.CharField())


class ContributorProfileSerializer(serializers.Serializer):
    """Profile header returned by the contributions endpoint."""

    id = serializers.IntegerField(source="pk", read_only=True)
    username = serializers.CharField(source="get_username", read_only=True)
    groups = serializers.SerializerMethodField()
    edit_count = serializers.IntegerField(read_only=True)
    registration = serializers.DateTimeField(source="date_joined", read_only=True)
    blocked = serializers.BooleanField(source="is_currently_blocked", read_only=True)

    def get_groups(self, obj) -> list[str]:
        """Return sorted group names."""
        return list(obj.groups.order_by("name").values_list("name", flat=True))
