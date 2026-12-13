"""TemplateData API views.

The template page is addressed by its title without the ``Template:`` prefix in
the URL, so ``GET /api/v1/templates/Infobox/templatedata`` covers the common case
while subpage titles use a slash (the path converter accepts them).
"""

from __future__ import annotations

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.serializers import TemplateDataWriteSerializer
from apps.core.constants import SlotRole
from apps.core.exceptions import PageNotFound
from apps.core.models.page import Page
from apps.core.namespaces import TEMPLATE
from apps.core.permissions import require
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.template.services.templatedata import (
    TemplateDataNotFound,
    parse_templatedata,
    set_templatedata,
)


def _resolve_template(lookup: str) -> Page:
    """Resolve a Template-namespace title or raise a 404."""
    resolution = resolve_title(lookup, TEMPLATE)
    page = resolution.page
    if page.namespace != TEMPLATE:
        raise PageNotFound(details={"title": lookup})
    return page


def _template_data_payload(page: Page, revision) -> dict:
    """Return the API wrapper around a revision's parsed TemplateData.

    Raises:
        TemplateDataNotFound: If the revision's main slot has no ``<templatedata>``
            block.
    """
    data = parse_templatedata(get_revision_state(revision)[SlotRole.MAIN].text)
    if data is None:
        raise TemplateDataNotFound(details={"title": page.primary_title or ""})
    return {
        "title": page.primary_title or "",
        "page_id": page.pk,
        "base_revid": revision.pk,
        "templatedata": data,
    }


class TemplateDataView(APIView):
    """Read or replace a template page's TemplateData."""

    serializer_class = TemplateDataWriteSerializer

    @extend_schema(
        operation_id="api_template_templatedata_retrieve",
        responses={200: OpenApiTypes.OBJECT, 404: OpenApiTypes.OBJECT},
    )
    def get(self, request, lookup: str):
        """Return the parsed TemplateData and its current base revision."""
        page = _resolve_template(lookup)
        require(request.user, "read", page)
        revision = page.current_revision
        if revision is None:
            raise TemplateDataNotFound(details={"title": page.primary_title or ""})
        return Response(_template_data_payload(page, revision))

    @extend_schema(
        operation_id="api_template_templatedata_update",
        request=TemplateDataWriteSerializer,
        responses={200: OpenApiTypes.OBJECT},
    )
    def put(self, request, lookup: str):
        """Replace the TemplateData block, preserving surrounding wikitext."""
        return self._update(request, lookup)

    @extend_schema(
        operation_id="api_template_templatedata_update_post",
        request=TemplateDataWriteSerializer,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request, lookup: str):
        """Replace the TemplateData block, preserving surrounding wikitext."""
        return self._update(request, lookup)

    def _update(self, request, lookup: str) -> Response:
        """Validate the payload, write an ordinary revision and return the result."""
        page = _resolve_template(lookup)
        require(request.user, "edit", page)
        serializer = TemplateDataWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        revision = set_templatedata(
            page_id=page.pk,
            author=request.user,
            base_revid=data["base_revid"],
            data=data["templatedata"],
            comment=data.get("comment", ""),
            minor=data.get("minor", False),
        )
        return Response(_template_data_payload(page, revision))
