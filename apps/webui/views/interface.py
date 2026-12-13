"""Browser page for discovering and customizing interface messages."""

from __future__ import annotations

from urllib.parse import quote

from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import render
from django.utils.translation import get_language

from apps.core.permissions import can
from apps.interface.constants import RESERVED_MESSAGE_KEYS, SIDEBAR_KEY
from apps.interface.services.catalog import message_catalog
from apps.interface.services.messages import normalize_language, site_asset, ui
from apps.webui.links import wiki_edit_url

PAGE_SIZE = 100
"""Rows per page in the message catalogue."""


def all_messages_view(request) -> HttpResponse:
    """List interface keys, their defaults and any ``Djanki:``-namespace override."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    language = normalize_language(get_language())
    query = (request.GET.get("q") or "").strip()[:255]
    catalogue = message_catalog(language=language, query=query)
    page_obj = Paginator(catalogue, PAGE_SIZE).get_page(request.GET.get("page"))

    can_edit = can(request.user, "edit_interface")
    for row in page_obj:
        key = str(row["key"])
        page_title = str(row["page_title"] or "")
        row["edit_url"] = wiki_edit_url(f"Djanki:{page_title or key}")
        row["language_edit_url"] = wiki_edit_url(f"Djanki:{key}/{language}") if language else ""

    assets = [
        {
            "key": key,
            "text": site_asset(key),
            "edit_url": wiki_edit_url(f"Djanki:{key}"),
        }
        for key in sorted(RESERVED_MESSAGE_KEYS - {SIDEBAR_KEY})
    ]
    return render(
        request,
        "webui/special/all_messages.html",
        {
            "language": language,
            "query": query,
            "query_prefix": f"q={quote(query)}&" if query else "",
            "page_obj": page_obj,
            "rows": page_obj.object_list,
            "can_edit": can_edit,
            "assets": assets,
            "sidebar_text": site_asset(SIDEBAR_KEY),
            "sidebar_edit_url": wiki_edit_url("Djanki:Sidebar"),
            "prev_label": ui("Previous"),
            "next_label": ui("Next"),
        },
    )
