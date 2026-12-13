"""Namespace registry API views."""

from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.namespaces import is_known_namespace, namespaces_info
from apps.core.permissions import require


class NamespaceSerializer(serializers.Serializer):
    """One registry entry."""

    id = serializers.IntegerField()
    name = serializers.CharField()
    case = serializers.CharField()
    aliases = serializers.ListField(child=serializers.CharField(), required=False)
    talk_namespace_id = serializers.IntegerField(allow_null=True)


class NamespacesView(APIView):
    """Expose the namespace registry: ids, names and case rules."""

    serializer_class = NamespaceSerializer

    def get(self, request):
        """Return all registry entries in id order."""
        require(request.user, "read")
        return Response({"namespaces": NamespaceSerializer(namespaces_info(), many=True).data})


def ensure_known_namespace(namespace: int) -> None:
    """Shared guard for endpoints taking a namespace query parameter.

    Raises:
        serializers.ValidationError: If the namespace is not in the registry.
    """
    if not is_known_namespace(namespace):
        raise serializers.ValidationError({"namespace": "Unknown namespace"})
