"""Page API views."""

from drf_spectacular.utils import extend_schema
from django.db.models import OuterRef, Subquery
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.permissions import CanReadPage
from apps.api.serializers import (
    CreatePageSerializer,
    DeletePageSerializer,
    EditPageSerializer,
    MovePageSerializer,
    NukePageSerializer,
    PageSerializer,
    ProtectPageSerializer,
    RestorePageSerializer,
    RevisionBriefSerializer,
    RevisionSerializer,
    RollbackPageSerializer,
    WatchedPageSerializer,
    WatchPageSerializer,
)
from apps.core.exceptions import PermissionDenied
from apps.core.models.page import Page
from apps.core.permissions import can_review_suppressed, can_view_deleted, require
from apps.core.selectors import (
    get_page_for_read,
    page_history,
    revision_tags_prefetch,
    visible_pages,
)
from apps.core.services.moves import move_page
from apps.core.services.nuke import nuke_delete, nuke_preview
from apps.core.services.pages import (
    create_page,
    delete_page,
    edit_page,
    restore_page,
)
from apps.core.services.protection import protect_page
from apps.core.services.rollback import rollback_page
from apps.user.models import Watch, WikiUser
from apps.user.network import client_ip
from apps.user.services.watchlist import (
    unwatch_page,
    watch_page,
    watchlist_pages,
)


def _resolve_rollback_target(data: dict) -> WikiUser:
    """Return the rollback target account named by ``user_id`` or ``user``.

    Raises:
        ValidationError: If the identifier does not match an account.
    """
    user_id = data.get("user_id")
    if user_id is not None:
        try:
            return WikiUser.objects.get(pk=user_id)
        except WikiUser.DoesNotExist as exc:
            raise ValidationError({"user_id": "No account has that id"}) from exc

    username = (data.get("user") or "").strip()
    try:
        return WikiUser.objects.get(username__iexact=username)
    except WikiUser.DoesNotExist as exc:
        raise ValidationError({"user": "No account has that username"}) from exc


class PageListCreateView(APIView):
    """List pages or create a new page."""

    serializer_class = PageSerializer

    @extend_schema(operation_id="api_pages_list", responses=PageSerializer(many=True))
    def get(self, request):
        """Return a paginated page list."""
        deleted = request.query_params.get("is_deleted")
        if deleted is None:
            include_deleted = False
        else:
            include_deleted = deleted.lower() in {"1", "true", "yes"}
            if include_deleted and not can_view_deleted(request.user):
                raise PermissionDenied("You may not list deleted pages")

        queryset = visible_pages(request.user, include_deleted=include_deleted)
        namespace = request.query_params.get("namespace")
        if namespace is not None:
            try:
                queryset = queryset.filter(namespace=int(namespace))
            except (TypeError, ValueError) as exc:
                raise ValidationError({"namespace": "This must be an integer"}) from exc

        # PageSerializer reads protections, category bindings and the current
        # revision's tags per page; prefetch once so listing stays O(1) queries.
        queryset = queryset.prefetch_related(
            "protections",
            "category_bindings",
            revision_tags_prefetch("current_revision__revision_tags"),
        )

        paginator = PageNumberPagination()
        page: list[Page] = list(paginator.paginate_queryset(queryset, request, view=self) or [])
        return paginator.get_paginated_response(PageSerializer(page, many=True).data)

    def post(self, request):
        """Create a page and its first revision."""
        serializer = CreatePageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        page = create_page(
            title=data["title"],
            main_content=data["main"],
            author=request.user,
            content_model=data.get("content_model", "markdown"),
            properties=data.get("properties"),
            namespace=data.get("namespace", 0),
            comment=data.get("comment", ""),
            request_ip=client_ip(request._request),
            additional_slots={
                role: (slot["content_model"], slot["content"])
                for role, slot in data.get("additional_slots", {}).items()
            },
            tags=data.get("tags"),
        ).value
        return Response(PageSerializer(page).data, status=status.HTTP_201_CREATED)


class PageDetailView(APIView):
    """Read or soft-delete a page."""

    permission_classes = [CanReadPage]
    serializer_class = PageSerializer

    @extend_schema(operation_id="api_pages_retrieve", responses=PageSerializer)
    def get(self, request, page_id: int):
        """Return page metadata, including its representative image."""
        page = get_page_for_read(page_id)
        self.check_object_permissions(request, page)
        serializer = PageSerializer(
            page,
            context={
                "request": request,
                "include_page_image": True,
                "include_watchers": True,
            },
        )
        return Response(serializer.data)

    def delete(self, request, page_id: int):
        """Soft-delete a page."""
        serializer = DeletePageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        delete_page(
            page_id=page_id,
            author=request.user,
            base_revid=serializer.validated_data["base_revid"],
            reason=serializer.validated_data.get("reason", ""),
            tags=serializer.validated_data.get("tags"),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class PageNukeView(APIView):
    """Preview or run Nuke-style mass deletion by title prefix (ADR 0043)."""

    serializer_class = NukePageSerializer

    @extend_schema(operation_id="api_pages_nuke", request=NukePageSerializer)
    def post(self, request):
        """Return matching pages, or delete them when ``dry_run`` is false."""
        serializer = NukePageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data.get("dry_run", True):
            preview = nuke_preview(
                pattern=data["pattern"],
                namespace=data["namespace"],
                limit=data.get("limit"),
                performer=request.user,
            )
            return Response(
                {
                    "dry_run": True,
                    "pattern": preview.pattern,
                    "namespace": preview.namespace,
                    "limit": preview.limit,
                    "truncated": preview.truncated,
                    "matched": len(preview.items),
                    "deletable": preview.deletable_count,
                    "pages": [
                        {
                            "page_id": item.page_id,
                            "title": item.title,
                            "namespace": item.namespace,
                            "base_revid": item.base_revid,
                            "deletable": item.deletable,
                            "skip_reason": item.skip_reason,
                        }
                        for item in preview.items
                    ],
                }
            )

        result = nuke_delete(
            pattern=data["pattern"],
            namespace=data["namespace"],
            limit=data.get("limit"),
            performer=request.user,
            reason=data.get("reason", ""),
            page_ids=data.get("page_ids"),
        )
        return Response(
            {
                "dry_run": False,
                "pattern": result.pattern,
                "namespace": result.namespace,
                "limit": result.limit,
                "deleted": result.deleted_count,
                "failed": result.failed_count,
                "pages": [
                    {
                        "page_id": item.page_id,
                        "title": item.title,
                        "namespace": item.namespace,
                        "deleted": item.deleted,
                        "reason": item.reason,
                    }
                    for item in result.items
                ],
            }
        )


class PageEditView(APIView):
    """Create a new revision for a page."""

    serializer_class = EditPageSerializer

    def post(self, request, page_id: int):
        """Apply an edit with mandatory optimistic concurrency."""
        serializer = EditPageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        revision = edit_page(
            page_id=page_id,
            author=request.user,
            base_revid=data["base_revid"],
            main=data.get("main"),
            content_model=data.get("content_model"),
            properties=data.get("properties"),
            comment=data.get("comment", ""),
            minor=data.get("minor", False),
            bot=data.get("bot", False),
            request_ip=client_ip(request._request),
            additional_slots={
                role: (slot["content_model"], slot["content"])
                for role, slot in data.get("additional_slots", {}).items()
            },
            tags=data.get("tags"),
        ).value
        return Response(RevisionSerializer(revision).data)


class PageRevisionsView(APIView):
    """Return a page's revision history."""

    permission_classes = [CanReadPage]
    serializer_class = RevisionBriefSerializer

    def get(self, request, page_id: int):
        """Return paginated revisions."""
        page = get_page_for_read(page_id)
        self.check_object_permissions(request, page)
        queryset = page_history(page)
        if not can_review_suppressed(request.user):
            queryset = queryset.filter(suppressed=False)
        paginator = PageNumberPagination()
        revisions = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(RevisionBriefSerializer(revisions, many=True).data)


class PageRestoreView(APIView):
    """Restore a soft-deleted page."""

    serializer_class = RestorePageSerializer

    def post(self, request, page_id: int):
        """Restore a page and rebuild its title bindings."""
        serializer = RestorePageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        page = restore_page(
            page_id=page_id,
            author=request.user,
            base_revid=serializer.validated_data["base_revid"],
            reason=serializer.validated_data.get("reason", ""),
            tags=serializer.validated_data.get("tags"),
        ).value
        return Response(PageSerializer(page).data)


class PageMoveView(APIView):
    """Move, rename or swap a page title."""

    serializer_class = MovePageSerializer

    def post(self, request, page_id: int):
        """Move a page to a new primary title."""
        serializer = MovePageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        result = move_page(
            page_id=page_id,
            new_title=data["new_title"],
            author=request.user,
            base_revid=data["base_revid"],
            reason=data.get("reason", ""),
            create_redirect=data.get("create_redirect", True),
            conflict_policy=data.get("conflict_policy", "fail"),
            tags=data.get("tags"),
            request_ip=client_ip(request._request),
        ).value
        payload = {
            "page": PageSerializer(result.page).data,
            "revision": RevisionSerializer(result.revision).data,
            "old_primary": result.old_primary,
            "new_primary": result.new_primary,
            "redirect_page": (
                PageSerializer(result.redirect_page).data if result.redirect_page else None
            ),
            "target_page": (
                PageSerializer(result.target_page).data if result.target_page else None
            ),
            "target_revision": (
                RevisionSerializer(result.target_revision).data if result.target_revision else None
            ),
        }
        return Response(payload)


class PageRollbackView(APIView):
    """Roll back one user's newest consecutive edits on a page."""

    serializer_class = RollbackPageSerializer

    def post(self, request, page_id: int):
        """Create the restoring revision and return it."""
        serializer = RollbackPageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        target_user = _resolve_rollback_target(data)
        revision = rollback_page(
            page_id=page_id,
            actor=request.user,
            target_user=target_user,
            base_revid=data["base_revid"],
            summary=data.get("summary", ""),
        ).value
        return Response(RevisionSerializer(revision).data)


class PageProtectView(APIView):
    """Set a page's protection levels."""

    serializer_class = ProtectPageSerializer

    def post(self, request, page_id: int):
        """Update protection after checking the protect permission."""
        serializer = ProtectPageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        page = protect_page(
            page_id=page_id,
            author=request.user,
            protection=serializer.validated_data["protection"],
            base_revid=serializer.validated_data["base_revid"],
            reason=serializer.validated_data.get("reason", ""),
            expires_at=serializer.validated_data.get("expires_at"),
            cascade=serializer.validated_data.get("cascade", False),
            tags=serializer.validated_data.get("tags"),
        ).value
        return Response(PageSerializer(page).data)


class PageWatchView(APIView):
    """Add or remove a page from the caller's watchlist."""

    serializer_class = WatchPageSerializer

    @extend_schema(
        operation_id="api_page_watch",
        request=WatchPageSerializer,
        responses=PageSerializer,
    )
    def post(self, request, page_id: int):
        """Start watching a page, optionally until an ISO-8601 ``expires_at``.

        A missing or null expiry means the watch never expires.
        """
        page = get_page_for_read(page_id)
        if not request.user.is_authenticated:
            raise PermissionDenied("Sign in to manage your watchlist")
        require(request.user, "read", page)
        serializer = WatchPageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        expires_at = serializer.validated_data.get("expires_at")
        watching = watch_page(user=request.user, page=page, expires_at=expires_at)
        return Response(
            {
                "page_id": page.pk,
                "watching": True,
                "created": watching,
                "expires_at": expires_at,
            }
        )

    @extend_schema(operation_id="api_page_unwatch", request=None, responses=PageSerializer)
    def delete(self, request, page_id: int):
        """Stop watching a page."""
        page = get_page_for_read(page_id)
        if not request.user.is_authenticated:
            raise PermissionDenied("Sign in to manage your watchlist")
        removed = unwatch_page(user=request.user, page=page)
        return Response({"page_id": page.pk, "watching": False, "removed": removed})


class WatchlistView(APIView):
    """List the caller's visible watched pages."""

    serializer_class = WatchedPageSerializer

    @extend_schema(operation_id="api_watchlist", responses=WatchedPageSerializer(many=True))
    def get(self, request):
        """Return a paginated watchlist including each watch's expiry."""
        if not request.user.is_authenticated:
            raise PermissionDenied("Sign in to manage your watchlist")
        expiry = Watch.objects.filter(user=request.user, page_id=OuterRef("pk")).values(
            "expires_at"
        )[:1]
        queryset = (
            watchlist_pages(request.user)
            .annotate(watch_expires_at=Subquery(expiry))
            .prefetch_related("protections", "category_bindings")
        )
        paginator = PageNumberPagination()
        page: list[Page] = list(paginator.paginate_queryset(queryset, request, view=self) or [])
        return paginator.get_paginated_response(WatchedPageSerializer(page, many=True).data)
