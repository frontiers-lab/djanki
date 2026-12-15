"""Service-to-service endpoints under ``/internal/v1/``.

These routes are not part of the public API and are excluded from the OpenAPI
schema. They require the shared token in ``DJANKI_INTERNAL_TOKEN``; when the
setting is empty the routes behave as if they do not exist. Deployments must also
keep ``/internal/`` out of the public ingress (ADR 0014).
"""

from __future__ import annotations

import hmac

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.models.page import Page
from apps.core.namespaces import MEDIAWIKI
from apps.core.permissions import can
from apps.core.services.parser import (
    MARKDOWN_PARSE_CONTRACT_NAME,
    MARKDOWN_PARSE_CONTRACT_VERSION,
    PARSER_CONTRACT_NAME,
    PARSER_CONTRACT_VERSION,
    parse_markdown_facts,
    parse_wikitext,
)
from apps.search.conformance import (
    CONTRACT_NAME as SEARCH_CONTRACT_NAME,
    CONTRACT_VERSION as SEARCH_CONTRACT_VERSION,
    DEFAULT_LIMIT as SEARCH_DEFAULT_LIMIT,
    MAX_LIMIT as SEARCH_MAX_LIMIT,
)
from apps.search.services.index import search_documents, search_snippet
from apps.search.services.remote import get_client, remote_search_configured
from apps.user.models import WikiUser


class InternalParseRequestSerializer(serializers.Serializer):
    """Request body for the internal parse endpoint."""

    wikitext = serializers.CharField(
        allow_blank=True,
        trim_whitespace=False,
        max_length=1_000_000,
    )


class InternalParseMarkdownRequestSerializer(serializers.Serializer):
    """Request body for the internal Markdown fact endpoint."""

    markdown = serializers.CharField(
        allow_blank=True,
        trim_whitespace=False,
        max_length=1_000_000,
    )


class InternalSearchQuerySerializer(serializers.Serializer):
    """Query parameters for the internal search endpoint."""

    q = serializers.CharField(min_length=1, max_length=255, trim_whitespace=True)
    limit = serializers.IntegerField(
        min_value=1, max_value=SEARCH_MAX_LIMIT, default=SEARCH_DEFAULT_LIMIT
    )
    offset = serializers.IntegerField(min_value=0, default=0)
    user = serializers.CharField(required=False, allow_blank=False, max_length=150)


class InternalParseView(APIView):
    """Parse wikitext through the registered engine and return contract v1 facts."""

    authentication_classes = []
    permission_classes = []
    throttle_classes = []
    parser_classes = [JSONParser]

    @extend_schema(exclude=True)
    def post(self, request):
        """Return the parse-v1 response for the supplied wikitext."""
        _require_internal_token(request)
        serializer = InternalParseRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parsed = parse_wikitext(serializer.validated_data["wikitext"])
        response = Response(
            {
                "redirect_target": parsed.redirect_target,
                "link_targets": parsed.link_targets,
                "template_targets": parsed.template_targets,
                "sections": parsed.sections,
                "categories": parsed.categories,
                "images": parsed.images,
                "external_links": parsed.external_links,
            }
        )
        response["X-Djanki-Contract"] = f"{PARSER_CONTRACT_NAME}/{PARSER_CONTRACT_VERSION}"
        return response


class InternalParseMarkdownView(APIView):
    """Parse Markdown into contract facts through the registered engine."""

    authentication_classes = []
    permission_classes = []
    throttle_classes = []
    parser_classes = [JSONParser]

    @extend_schema(exclude=True)
    def post(self, request):
        """Return the Markdown fact response for the supplied document."""
        _require_internal_token(request)
        serializer = InternalParseMarkdownRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        parsed = parse_markdown_facts(serializer.validated_data["markdown"])
        response = Response(
            {
                "link_targets": parsed.link_targets,
                "template_targets": parsed.template_targets,
                "external_links": parsed.external_links,
                "images": parsed.images,
            }
        )
        response["X-Djanki-Contract"] = (
            f"{MARKDOWN_PARSE_CONTRACT_NAME}/{MARKDOWN_PARSE_CONTRACT_VERSION}"
        )
        return response


class InternalSearchView(APIView):
    """Query the search-v1 contract on behalf of the trusted internal caller."""

    authentication_classes = []
    permission_classes = []
    throttle_classes = []

    @extend_schema(exclude=True)
    def get(self, request):
        """Return search-v1 hits, enforcing the actor's read permission."""
        _require_internal_token(request)
        serializer = InternalSearchQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        params = serializer.validated_data
        actor = _resolve_actor(params.get("user"))
        if not can(actor, "read"):
            raise PermissionDenied("You may not search this wiki")
        client = get_client()
        if client is not None and remote_search_configured():
            results = _visible_remote_hits(
                client.search(
                    params["q"],
                    limit=params["limit"],
                    offset=params["offset"],
                )
            )
            response = Response({"results": results})
            response["X-Djanki-Contract"] = f"{SEARCH_CONTRACT_NAME}/{SEARCH_CONTRACT_VERSION}"
            return response
        documents = list(
            search_documents(query=params["q"], user=actor)[
                params["offset"] : params["offset"] + params["limit"]
            ]
        )
        response = Response(
            {
                "results": [
                    {
                        "page_id": document.page_id,
                        "revision_id": document.source_revision_id,
                        "title": document.title,
                        "snippet": search_snippet(document, params["q"]),
                    }
                    for document in documents
                ]
            }
        )
        response["X-Djanki-Contract"] = f"{SEARCH_CONTRACT_NAME}/{SEARCH_CONTRACT_VERSION}"
        return response


def _visible_remote_hits(results: list[dict]) -> list[dict]:
    """Re-apply database visibility to remote hits so a stale index cannot leak."""
    page_ids: list[int] = []
    for result in results:
        if isinstance(result, dict) and isinstance(result.get("page_id"), int):
            page_ids.append(result["page_id"])
    visible = set(
        Page.objects.filter(
            pk__in=page_ids,
            is_deleted=False,
            is_suppressed=False,
            current_revision__suppressed=False,
        )
        .exclude(namespace=MEDIAWIKI)
        .values_list("pk", flat=True)
    )
    return [
        result
        for result in results
        if isinstance(result, dict) and result.get("page_id") in visible
    ]


def _resolve_actor(username: str | None):
    """Return the user an internal search runs as, or the anonymous principal.

    Raises:
        ValidationError: If ``username`` does not name an existing user.
    """
    if username is None:
        return AnonymousUser()
    try:
        return WikiUser.objects.get(username=username)
    except WikiUser.DoesNotExist:
        raise ValidationError({"user": ["No such user."]}) from None


def _require_internal_token(request) -> None:
    """Reject calls unless the shared internal token matches.

    Raises:
        Http404: If no token is configured, so the endpoint looks absent.
        PermissionDenied: If the caller's token is missing or wrong.
    """
    configured = getattr(settings, "DJANKI_INTERNAL_TOKEN", "")
    if not configured:
        raise Http404
    provided = request.headers.get("X-Djanki-Internal-Token", "")
    if not hmac.compare_digest(provided, str(configured)):
        raise PermissionDenied("A valid internal token is required")
