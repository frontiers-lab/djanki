"""REST views for the thanks action."""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers.echo import ThanksSerializer
from apps.core.services.revisions import resolve_revision
from apps.echo.services.thanks import give_thanks


class RevisionThanksView(APIView):
    """Thank the author of one revision by revid or readable slug."""

    serializer_class = ThanksSerializer

    @extend_schema(request=None, responses=ThanksSerializer)
    def post(self, request, lookup: str):
        """Record a thanks after the service checks authentication and ownership."""
        revision = resolve_revision(lookup)
        thanks = give_thanks(revision_id=revision.pk, actor=request.user)
        return Response(ThanksSerializer(thanks).data, status=status.HTTP_201_CREATED)
