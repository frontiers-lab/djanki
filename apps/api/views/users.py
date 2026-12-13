"""User and IP block API views."""

from django.contrib.auth import get_user_model
from rest_framework import serializers, status
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers.users import (
    BlockSerializer,
    BlockUserSerializer,
    LiftBlockSerializer,
    PlaceBlockSerializer,
    RenameUserSerializer,
    UnblockUserSerializer,
)
from apps.core.permissions import require
from apps.user.exceptions import UserNotFound
from apps.user.models import Block
from apps.user.services.blocks import (
    block_ip,
    block_user,
    unblock_block,
    unblock_ip,
    unblock_user,
)
from apps.user.services.rename import rename_user

User = get_user_model()


def get_user_or_404(user_id: int):
    """Return a user or raise ``UserNotFound``."""
    try:
        return User.objects.get(pk=user_id)
    except User.DoesNotExist as exc:
        raise UserNotFound(details={"user_id": user_id}) from exc


class UserBlockView(APIView):
    """Block a user."""

    serializer_class = BlockUserSerializer

    def post(self, request, user_id: int):
        """Create a block after permission checks."""
        serializer = BlockUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        block = block_user(
            target=get_user_or_404(user_id),
            blocked_by=request.user,
            reason=data["reason"],
            expires_at=data.get("expires_at"),
            autoblock=data.get("autoblock", False),
            no_create=data.get("no_create", False),
            noemail=data.get("noemail", True),
            allow_usertalk=data.get("allow_usertalk", False),
            hide_user=data.get("hide_user", False),
            restrictions=data.get("restrictions"),
        )
        return Response(
            BlockSerializer(block, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class UserUnblockView(APIView):
    """Lift all active blocks for a user."""

    serializer_class = UnblockUserSerializer

    def post(self, request, user_id: int):
        """Unblock a user and return the number of lifted blocks."""
        serializer = UnblockUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        count = unblock_user(
            target=get_user_or_404(user_id),
            unblocked_by=request.user,
            reason=serializer.validated_data.get("reason", ""),
        )
        return Response({"unblocked": count})


class UserRenameView(APIView):
    """Rename one account and optionally move its user pages (ADR 0042)."""

    serializer_class = RenameUserSerializer

    def post(self, request, user_id: int):
        """Apply the rename after the shared permission check."""
        require(request.user, "change_user_rights")
        target = get_user_or_404(user_id)
        serializer = RenameUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        result = rename_user(
            user=target,
            new_username=data["username"],
            performer=request.user,
            reason=data["reason"],
            move_pages=data["move_pages"],
        )
        return Response(
            {
                "id": result.user.pk,
                "old_username": result.old_username,
                "new_username": result.new_username,
                "moved_pages": result.moved_pages,
                "skipped_pages": result.skipped_pages,
            }
        )


class UserBlocksView(APIView):
    """Return a user's block history."""

    serializer_class = BlockSerializer

    def get(self, request, user_id: int):
        """Return paginated block rows."""
        require(request.user, "read")
        target = get_user_or_404(user_id)
        queryset = (
            target.blocks.select_related("target", "blocked_by")
            .prefetch_related("restrictions")
            .order_by("-start_at", "-id")
        )
        paginator = PageNumberPagination()
        blocks: list[Block] = paginator.paginate_queryset(queryset, request, view=self) or []
        return paginator.get_paginated_response(
            BlockSerializer(blocks, many=True, context={"request": request}).data
        )


class PlaceBlockView(APIView):
    """Block any target kind: a user, an IP address or a CIDR range."""

    serializer_class = PlaceBlockSerializer

    def post(self, request):
        """Create a block after permission checks in the service."""
        serializer = PlaceBlockSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        kwargs = {
            "blocked_by": request.user,
            "reason": data.get("reason", ""),
            "expires_at": data.get("expires_at"),
            "autoblock": data.get("autoblock", False),
            "no_create": data.get("no_create", False),
            "noemail": data.get("noemail", True),
            "restrictions": data.get("restrictions"),
        }
        if data["target_kind"] == "user":
            block = block_user(
                target=get_user_or_404(data["target_user_id"]),
                allow_usertalk=data.get("allow_usertalk", False),
                hide_user=data.get("hide_user", False),
                **kwargs,
            )
        elif data["target_kind"] == "ip":
            block = block_ip(ip=data["target_ip"], soft=data.get("soft", False), **kwargs)
        else:
            block = block_ip(range=data["target_range"], soft=data.get("soft", False), **kwargs)
        return Response(
            BlockSerializer(block, context={"request": request}).data,
            status=status.HTTP_201_CREATED,
        )


class LiftBlockView(APIView):
    """Lift every active block for a user, an IP address or an exact range."""

    serializer_class = LiftBlockSerializer

    def post(self, request):
        """Lift blocks and return the number of rows affected."""
        serializer = LiftBlockSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if data["target_kind"] == "user":
            count = unblock_user(
                target=get_user_or_404(data["target_user_id"]),
                unblocked_by=request.user,
                reason=data.get("reason", ""),
            )
        elif data["target_kind"] == "ip":
            count = unblock_ip(
                unblocked_by=request.user,
                reason=data.get("reason", ""),
                ip=data["target_ip"],
            )
        else:
            count = unblock_ip(
                unblocked_by=request.user,
                reason=data.get("reason", ""),
                range=data["target_range"],
            )
        return Response({"unblocked": count})


class LiftBlockByIdView(APIView):
    """Lift exactly one active block by its id."""

    serializer_class = UnblockUserSerializer

    def post(self, request, block_id: int):
        """Lift one block and its derived autoblocks."""
        serializer = UnblockUserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        count = unblock_block(
            block_id=block_id,
            unblocked_by=request.user,
            reason=serializer.validated_data.get("reason", ""),
        )
        return Response({"unblocked": count, "block_id": block_id})


class IpBlocksView(APIView):
    """Return the active blocks covering an IP address or range."""

    serializer_class = BlockSerializer

    def get(self, request):
        """Return paginated active blocks matching the ``ip`` query parameter."""
        require(request.user, "read")
        ip = request.query_params.get("ip")
        if not ip:
            raise serializers.ValidationError({"ip": "This query parameter is required"})
        matches = Block.active_blocks_for_ip(ip)
        paginator = PageNumberPagination()
        page = paginator.paginate_queryset(matches, request, view=self) or []
        return paginator.get_paginated_response(
            BlockSerializer(page, many=True, context={"request": request}).data
        )
