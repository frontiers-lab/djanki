"""Serializers for the thanks action."""

from __future__ import annotations

from rest_framework import serializers


class ThanksSerializer(serializers.Serializer):
    """One recorded thanks between an actor and a revision author."""

    revision_id = serializers.IntegerField(read_only=True)
    actor_id = serializers.IntegerField(read_only=True)
    actor = serializers.CharField(source="actor.username", read_only=True)
    recipient_id = serializers.IntegerField(source="revision.author_id", read_only=True)
    recipient = serializers.CharField(source="revision.author.username", read_only=True)
    created_at = serializers.DateTimeField(read_only=True)
