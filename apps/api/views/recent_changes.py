"""Chronological API view for recent page revisions."""

from rest_framework.pagination import PageNumberPagination
from rest_framework.views import APIView

from apps.api.serializers import RevisionBriefSerializer
from apps.core.models.revision import Revision
from apps.core.selectors import revision_tags_prefetch, visible_pages


class RecentChangesView(APIView):
    """List recent revisions for pages visible to the requesting user."""

    serializer_class = RevisionBriefSerializer

    def get(self, request):
        """Return a paginated, newest-first feed without revision slot content.

        ``?tag=NAME`` limits the feed to revisions carrying that change tag.
        """
        visible_page_ids = visible_pages(request.user).values("pk")
        queryset = (
            Revision.objects.filter(
                page_id__in=visible_page_ids,
                deleted=False,
                suppressed=False,
            )
            .select_related("page", "author")
            .prefetch_related(revision_tags_prefetch())
            .order_by("-created_at", "-pk")
        )
        tag = (request.query_params.get("tag") or "").strip()
        if tag:
            queryset = queryset.filter(revision_tags__tag__name=tag).distinct()
        paginator = PageNumberPagination()
        revisions = paginator.paginate_queryset(queryset, request, view=self)
        return paginator.get_paginated_response(RevisionBriefSerializer(revisions, many=True).data)
