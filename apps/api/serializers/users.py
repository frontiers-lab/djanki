"""User and block serializers."""

from rest_framework import serializers

from apps.core.permissions import can_view_hidden_block
from apps.user.models import Block, BlockRestriction

RESTRICTION_KIND_CHOICES = (
    BlockRestriction.Kind.ACTION,
    BlockRestriction.Kind.PAGE,
    BlockRestriction.Kind.NAMESPACE,
)


class BlockRestrictionSerializer(serializers.ModelSerializer):
    """A read-only partial-block restriction row."""

    class Meta:
        model = BlockRestriction
        fields = ["kind", "value"]


class BlockRestrictionInputSerializer(serializers.Serializer):
    """Input for one partial-block restriction.

    ``value`` is validated by the block service against the action whitelist, the
    namespace registry and title normalization, so the same rules apply to REST,
    MediaWiki and the web form.
    """

    kind = serializers.ChoiceField(choices=RESTRICTION_KIND_CHOICES)
    value = serializers.CharField(max_length=255, allow_blank=False)


class BlockSerializer(serializers.ModelSerializer):
    """A block history row."""

    target_username = serializers.CharField(source="target.username", read_only=True)
    target_label = serializers.CharField(read_only=True)
    is_active = serializers.BooleanField(read_only=True)
    restrictions = BlockRestrictionSerializer(many=True, read_only=True)
    autoblock_source: serializers.PrimaryKeyRelatedField = serializers.PrimaryKeyRelatedField(
        read_only=True
    )

    class Meta:
        model = Block
        fields = [
            "id",
            "target",
            "target_username",
            "target_ip",
            "target_range",
            "target_label",
            "blocked_by",
            "blocked_by_name",
            "reason",
            "start_at",
            "expires_at",
            "unblocked_at",
            "unblocked_by_name",
            "unblock_reason",
            "autoblock",
            "autoblock_source",
            "soft",
            "no_create",
            "noemail",
            "allow_usertalk",
            "hide_user",
            "restrictions",
            "is_active",
            "created_at",
        ]

    def to_representation(self, instance):
        """Redact a hidden target and its restrictions unless the caller may see it."""
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not can_view_hidden_block(user, instance):
            data["target"] = None
            data["target_username"] = None
            data["target_ip"] = None
            data["target_range"] = ""
            data["target_label"] = "(hidden)"
            # Page restrictions can reveal which pages the target edited, so they
            # are redacted together with the username.
            data["restrictions"] = []
        return data


class BlockUserSerializer(serializers.Serializer):
    """Input for blocking a user."""

    reason = serializers.CharField(required=False, allow_blank=True, default="")
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    autoblock = serializers.BooleanField(required=False, default=False)
    no_create = serializers.BooleanField(required=False, default=False)
    noemail = serializers.BooleanField(required=False, default=True)
    allow_usertalk = serializers.BooleanField(required=False, default=False)
    hide_user = serializers.BooleanField(required=False, default=False)
    restrictions = BlockRestrictionInputSerializer(many=True, required=False)

    def validate(self, attrs):
        """Reject an empty restriction list and hide-user combinations."""
        if "restrictions" in attrs and not attrs["restrictions"]:
            raise serializers.ValidationError(
                {"restrictions": "A partial block requires at least one restriction"}
            )
        if attrs.get("restrictions") and attrs.get("hide_user", False):
            raise serializers.ValidationError(
                {"restrictions": "hide_user cannot be combined with partial restrictions"}
            )
        return attrs


class PlaceBlockSerializer(serializers.Serializer):
    """Input for blocking any target kind: a user, an IP or a CIDR range.

    Exactly one target field must be present.
    """

    target_user_id = serializers.IntegerField(required=False)
    target_ip = serializers.IPAddressField(required=False, allow_blank=True)
    target_range = serializers.CharField(required=False, allow_blank=True)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    expires_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    autoblock = serializers.BooleanField(required=False, default=False)
    soft = serializers.BooleanField(required=False, default=False)
    no_create = serializers.BooleanField(required=False, default=False)
    noemail = serializers.BooleanField(required=False, default=True)
    allow_usertalk = serializers.BooleanField(required=False, default=False)
    hide_user = serializers.BooleanField(required=False, default=False)
    restrictions = BlockRestrictionInputSerializer(many=True, required=False)

    def validate(self, attrs):
        """Require exactly one target field with a non-empty value."""
        targets = {
            "user": attrs.get("target_user_id"),
            "ip": attrs.get("target_ip") or None,
            "range": attrs.get("target_range") or None,
        }
        present = {kind for kind, value in targets.items() if value is not None}
        if len(present) != 1:
            raise serializers.ValidationError(
                "Provide exactly one of target_user_id, target_ip, target_range"
            )
        attrs["target_kind"] = present.pop()
        if attrs["target_kind"] == "user" and attrs.get("soft", False):
            raise serializers.ValidationError({"soft": "Soft blocks apply only to IP targets"})
        if attrs["target_kind"] != "user":
            if attrs.get("allow_usertalk", False):
                raise serializers.ValidationError(
                    {"allow_usertalk": "Only user blocks can allow talk-page edits"}
                )
            if attrs.get("hide_user", False):
                raise serializers.ValidationError(
                    {"hide_user": "Only user blocks can hide a username"}
                )
        if "restrictions" in attrs and not attrs["restrictions"]:
            raise serializers.ValidationError(
                {"restrictions": "A partial block requires at least one restriction"}
            )
        if attrs.get("restrictions") and attrs.get("hide_user", False):
            raise serializers.ValidationError(
                {"restrictions": "hide_user cannot be combined with partial restrictions"}
            )
        return attrs


class LiftBlockSerializer(serializers.Serializer):
    """Input for lifting blocks by target."""

    target_user_id = serializers.IntegerField(required=False)
    target_ip = serializers.IPAddressField(required=False, allow_blank=True)
    target_range = serializers.CharField(required=False, allow_blank=True)
    reason = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        """Require exactly one target field with a non-empty value."""
        targets = {
            "user": attrs.get("target_user_id"),
            "ip": attrs.get("target_ip") or None,
            "range": attrs.get("target_range") or None,
        }
        present = {kind for kind, value in targets.items() if value is not None}
        if len(present) != 1:
            raise serializers.ValidationError(
                "Provide exactly one of target_user_id, target_ip, target_range"
            )
        attrs["target_kind"] = present.pop()
        return attrs


class UnblockUserSerializer(serializers.Serializer):
    """Input for unblocking a user."""

    reason = serializers.CharField(required=False, allow_blank=True, default="")


class RenameUserSerializer(serializers.Serializer):
    """Input for renaming an account (ADR 0042).

    Username rules (empty, length and uniqueness) are enforced by the shared
    account service so REST, the browser form and registration agree.
    """

    username = serializers.CharField(max_length=150, allow_blank=False)
    reason = serializers.CharField(required=False, allow_blank=True, default="")
    move_pages = serializers.BooleanField(required=False, default=True)
