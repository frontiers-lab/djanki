"""REST views for profiles, preferences, contributions and group rights."""

from __future__ import annotations

from django.contrib.auth.models import Group
from django.db.models import Count
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.exceptions import NotAuthenticated, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers import RevisionBriefSerializer
from apps.api.serializers.user_rights import (
    GroupSerializer,
    UserDetailSerializer,
    UserPreferencesSerializer,
    UserRightsChangeSerializer,
    UserRightsSerializer,
)
from apps.api.views.users import get_user_or_404
from apps.core.models.revision import Revision
from apps.core.permissions import can_review_suppressed, require
from apps.core.selectors import revision_tags_prefetch, visible_pages
from apps.core.services.patrol import patrol_revision
from apps.core.services.revisions import resolve_revision
from apps.user.services.preferences import get_preferences
from apps.user.services.rights import (
    GROUP_METADATA,
    change_user_groups,
    user_rights_state,
)


class UserDetailView(APIView):
    """Return one account's public profile."""

    serializer_class = UserDetailSerializer

    def get(self, request, user_id: int):
        """Return profile data after a read check."""
        require(request.user, "read")
        target = get_user_or_404(user_id)
        serializer = UserDetailSerializer(target, context={"request": request})
        return Response(serializer.data)


class UserRightsView(APIView):
    """Read or change one account's groups."""

    serializer_class = UserRightsSerializer

    def get(self, request, user_id: int):
        """Return current groups, grants and permissions."""
        require(request.user, "read")
        target = get_user_or_404(user_id)
        return Response(UserRightsSerializer(user_rights_state(target)).data)

    def post(self, request, user_id: int):
        """Add and remove groups through the rights service."""
        target = get_user_or_404(user_id)
        serializer = UserRightsChangeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        state = change_user_groups(
            target=target,
            actor=request.user,
            add=data.get("add", []),
            remove=data.get("remove", []),
            reason=data.get("reason", ""),
            expires_at=data.get("expires_at"),
        )
        return Response(UserRightsSerializer(state).data, status=status.HTTP_200_OK)


class PreferencesView(APIView):
    """Read and update the calling account's preferences."""

    serializer_class = UserPreferencesSerializer

    def get(self, request):
        """Return the caller's preferences."""
        if not request.user.is_authenticated:
            raise NotAuthenticated()
        preferences = get_preferences(request.user)
        return Response(UserPreferencesSerializer(preferences).data)

    def patch(self, request):
        """Apply a partial preferences update."""
        if not request.user.is_authenticated:
            raise NotAuthenticated()
        preferences = get_preferences(request.user)
        serializer = UserPreferencesSerializer(
            preferences,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class UserContributionsView(APIView):
    """Return one account's visible revisions."""

    serializer_class = RevisionBriefSerializer

    def get(self, request, user_id: int):
        """Return paginated contributions, optionally filtered by namespace."""
        require(request.user, "read")
        target = get_user_or_404(user_id)
        queryset = (
            Revision.objects.filter(
                author=target,
                deleted=False,
                page_id__in=visible_pages(request.user).values("pk"),
            )
            .select_related("page", "author")
            .prefetch_related(revision_tags_prefetch())
        )
        namespace = request.query_params.get("namespace", "")
        if namespace.isdigit():
            queryset = queryset.filter(page__namespace=int(namespace))
        before = request.query_params.get("before", "")
        if before:
            parsed = parse_datetime(before)
            if parsed is None:
                raise ValidationError({"before": "Enter an ISO 8601 timestamp."})
            queryset = queryset.filter(created_at__lt=parsed)
        if not can_review_suppressed(request.user):
            queryset = queryset.filter(suppressed=False)
        paginator = PageNumberPagination()
        paginator.page_size_query_param = "limit"
        paginator.max_page_size = 500
        page = paginator.paginate_queryset(
            queryset.order_by("-created_at", "-pk"), request, view=self
        )
        return paginator.get_paginated_response(RevisionBriefSerializer(page, many=True).data)


class GroupsView(APIView):
    """Return every group, its metadata and its permissions."""

    serializer_class = GroupSerializer

    def get(self, request):
        """Return the group matrix after a read check."""
        require(request.user, "read")
        groups = (
            Group.objects.prefetch_related("permissions")
            .annotate(member_count=Count("user"))
            .order_by("name")
        )
        rows = []
        for group in groups:
            metadata = GROUP_METADATA.get(group.name)
            rows.append(
                {
                    "name": group.name,
                    "label": metadata.label if metadata else group.name,
                    "description": metadata.description if metadata else "",
                    "implicit": metadata.implicit if metadata else False,
                    "members": group.member_count,
                    "permissions": sorted(
                        f"{permission.content_type.app_label}.{permission.codename}"
                        for permission in group.permissions.all()
                    ),
                }
            )
        return Response(GroupSerializer(rows, many=True).data)


class RevisionPatrolView(APIView):
    """Mark a revision patrolled or unpatrolled."""

    def post(self, request, lookup: str):
        """Apply the patrol flag through the core service."""
        revision = resolve_revision(lookup)
        patrolled = bool(request.data.get("patrolled", True))
        updated = patrol_revision(
            revision_id=revision.pk,
            actor=request.user,
            patrolled=patrolled,
        )
        return Response({"revid": updated.pk, "patrolled": updated.patrolled})


__all__ = [
    "GroupsView",
    "PreferencesView",
    "RevisionPatrolView",
    "UserContributionsView",
    "UserDetailView",
    "UserRightsView",
]
