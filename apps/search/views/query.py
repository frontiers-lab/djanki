"""Read-only search API."""

from django.urls import reverse
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.namespaces import is_known_namespace, namespace_name
from apps.search.models import SearchDocument
from apps.search.services.index import (
    SearchSuggestion,
    search_documents,
    search_snippet,
    search_suggestions,
)


def parse_namespace_ids(raw: str) -> list[int]:
    """Parse comma-separated namespace ids, rejecting invalid or unknown values.

    Raises:
        serializers.ValidationError: With a ``namespace`` field error naming the
            first bad token.
    """
    namespaces: list[int] = []
    for token in raw.split(","):
        value = token.strip()
        if not value:
            continue
        if not value.isdigit() or not is_known_namespace(int(value)):
            raise serializers.ValidationError({"namespace": f"Unknown namespace: {value}"})
        namespaces.append(int(value))
    return sorted(set(namespaces))


def suggestion_url(suggestion: SearchSuggestion) -> str:
    """Return the site-relative page URL for a suggested title."""
    prefix = namespace_name(suggestion.namespace)
    title = f"{prefix}:{suggestion.title}" if prefix else suggestion.title
    return reverse("wiki-page", kwargs={"title": title})


class SearchQuerySerializer(serializers.Serializer):
    """Query input for the search endpoints."""

    q = serializers.CharField(min_length=1, max_length=255, trim_whitespace=True)
    namespace = serializers.CharField(required=False, allow_blank=True, max_length=255)

    def validate(self, attrs: dict) -> dict:
        """Parse the optional comma-separated namespace filter."""
        attrs["namespaces"] = parse_namespace_ids(attrs.get("namespace", ""))
        return attrs


class SearchResultSerializer(serializers.ModelSerializer):
    """A page hit with a plain-text contextual excerpt."""

    page_id = serializers.IntegerField(read_only=True)
    revision_id = serializers.IntegerField(source="source_revision_id", read_only=True)
    snippet = serializers.SerializerMethodField()

    class Meta:
        model = SearchDocument
        fields = ["page_id", "title", "revision_id", "snippet", "updated_at"]

    def get_snippet(self, obj) -> str:
        """Return a plain-text excerpt around the current query."""
        return search_snippet(obj, self.context["query"])


class SearchSuggestionSerializer(serializers.Serializer):
    """One did-you-mean candidate with its page link."""

    title = serializers.CharField(read_only=True)
    url = serializers.CharField(read_only=True)


class SearchSuggestionsResponseSerializer(serializers.Serializer):
    """Response envelope for the suggestions endpoint."""

    query = serializers.CharField(read_only=True)
    suggestions = SearchSuggestionSerializer(many=True, read_only=True)


class SearchView(APIView):
    """Search indexed current-page text and properties."""

    serializer_class = SearchResultSerializer

    @extend_schema(
        operation_id="api_search_pages",
        parameters=[SearchQuerySerializer],
        responses=SearchResultSerializer(many=True),
    )
    def get(self, request):
        """Return paginated search results, optionally filtered by namespace."""
        serializer = SearchQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        query = serializer.validated_data["q"]
        namespaces = serializer.validated_data["namespaces"]
        queryset = search_documents(
            query=query,
            user=request.user,
            namespaces=namespaces or None,
        )
        paginator = PageNumberPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        data = SearchResultSerializer(page, many=True, context={"query": query}).data
        return paginator.get_paginated_response(data)


class SearchSuggestionsView(APIView):
    """Return did-you-mean title suggestions for a query."""

    serializer_class = SearchSuggestionSerializer

    @extend_schema(
        operation_id="api_search_suggestions",
        parameters=[SearchQuerySerializer],
        responses=SearchSuggestionsResponseSerializer,
    )
    def get(self, request):
        """Return up to five close title matches, subject to read permission."""
        serializer = SearchQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        query = serializer.validated_data["q"]
        suggestions = search_suggestions(query=query, user=request.user)
        return Response(
            {
                "query": query,
                "suggestions": [
                    {"title": suggestion.title, "url": suggestion_url(suggestion)}
                    for suggestion in suggestions
                ],
            }
        )
