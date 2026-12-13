"""REST administration for revision change tags (ADR 0034)."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers.tags import (
    ChangeTagSerializer,
    DefineChangeTagSerializer,
    SetTagActiveSerializer,
    TagRevisionApplicationSerializer,
)
from apps.core.exceptions import UnknownTag
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.permissions import can_review_suppressed, require
from apps.core.selectors import public_tag_usage_count, visible_pages
from apps.core.services.tags import define_change_tag, set_change_tag_active


def _annotated_tag(tag: ChangeTag) -> ChangeTag:
    """Return ``tag`` reloaded with the usage count annotation for serialization."""
    return ChangeTag.objects.annotate(usage_count=public_tag_usage_count()).get(pk=tag.pk)


def _active_param(raw: str | None) -> bool | None:
    """Parse an optional boolean ``active`` query parameter.

    Raises:
        rest_framework.serializers.ValidationError: If the value is not boolean-like.
    """
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "active"}:
        return True
    if value in {"0", "false", "no", "inactive"}:
        return False
    raise serializers.ValidationError({"active": "Use a boolean value."})


class TagListCreateView(APIView):
    """List change tags or define/update one."""

    serializer_class = ChangeTagSerializer

    @extend_schema(operation_id="api_tags_list", responses=ChangeTagSerializer(many=True))
    def get(self, request):
        """Return a paginated tag registry with application counts."""
        require(request.user, "read")
        queryset = ChangeTag.objects.annotate(usage_count=public_tag_usage_count()).order_by("name")
        name = (request.query_params.get("name") or "").strip()
        if name:
            queryset = queryset.filter(name__icontains=name)
        active = _active_param(request.query_params.get("active"))
        if active is not None:
            queryset = queryset.filter(active=active)
        paginator = PageNumberPagination()
        tags = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(ChangeTagSerializer(tags, many=True).data)

    @extend_schema(
        operation_id="api_tag_define",
        request=DefineChangeTagSerializer,
        responses=ChangeTagSerializer,
    )
    def post(self, request):
        """Define a tag or update its display name and description."""
        serializer = DefineChangeTagSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        tag = define_change_tag(
            name=data["name"],
            display_name=data.get("display_name", ""),
            description=data.get("description", ""),
            actor=request.user,
        )
        return Response(ChangeTagSerializer(_annotated_tag(tag)).data)


class TagDetailView(APIView):
    """Change one tag's active state."""

    serializer_class = ChangeTagSerializer

    @extend_schema(
        operation_id="api_tag_set_active",
        request=SetTagActiveSerializer,
        responses=ChangeTagSerializer,
    )
    def patch(self, request, name: str):
        """Activate or deactivate a tag without deleting its history."""
        serializer = SetTagActiveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tag = set_change_tag_active(
            name=name,
            active=serializer.validated_data["active"],
            actor=request.user,
        )
        return Response(ChangeTagSerializer(_annotated_tag(tag)).data)


class TagRevisionsView(APIView):
    """List the revisions a tag is applied to, for auditors."""

    serializer_class = TagRevisionApplicationSerializer

    @extend_schema(
        operation_id="api_tag_revisions",
        responses=TagRevisionApplicationSerializer(many=True),
    )
    def get(self, request, name: str):
        """Return paginated applications visible to the requesting reader."""
        require(request.user, "read")
        if not ChangeTag.objects.filter(name=name).exists():
            raise UnknownTag(details={"tags": [name]})
        queryset = (
            RevisionTag.objects.filter(
                tag__name=name,
                revision__deleted=False,
                revision__page_id__in=visible_pages(request.user).values("pk"),
            )
            .select_related("tag", "revision")
            .order_by("-revision__created_at", "-id")
        )
        if not can_review_suppressed(request.user):
            queryset = queryset.exclude(revision__suppressed=True)
        paginator = PageNumberPagination()
        applications = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(
            TagRevisionApplicationSerializer(applications, many=True).data
        )
