"""TemplateData API serializers."""

from __future__ import annotations

from rest_framework import serializers

#: Top-level keys that make up a bare TemplateData payload.
STRUCTURE_KEYS = ("description", "params", "paramOrder", "format", "maps")


class TemplateDataWriteSerializer(serializers.Serializer):
    """Validate a TemplateData write with mandatory optimistic concurrency.

    Callers may send the parsed structure under ``templatedata`` or flatten it
    into the top level (``description``, ``params``, ...). Sending both forms in
    one request is rejected rather than guessed at.
    """

    base_revid = serializers.IntegerField()
    templatedata = serializers.JSONField(required=False)
    comment = serializers.CharField(required=False, allow_blank=True, default="")
    minor = serializers.BooleanField(required=False, default=False)

    def validate(self, attrs):
        """Normalize the nested or flattened structure into ``templatedata``."""
        nested = attrs.get("templatedata")
        raw = self.initial_data if isinstance(self.initial_data, dict) else {}
        bare = {key: raw[key] for key in STRUCTURE_KEYS if key in raw}
        if nested is not None and bare:
            raise serializers.ValidationError(
                {"templatedata": "Provide either templatedata or top-level fields, not both"}
            )
        if nested is None:
            if not bare:
                raise serializers.ValidationError(
                    {"templatedata": "A templatedata object is required"}
                )
            nested = bare
        attrs["templatedata"] = nested
        return attrs
