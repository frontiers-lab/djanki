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
from apps.interface.services.gadgets import gadget_definitions
from apps.interface.services.messages import normalize_language, site_asset, ui
from apps.interface.services.sidebar import sidebar_status
from apps.webui.links import wiki_edit_url

PAGE_SIZE = 100
"""Rows per page in the message catalogue."""


def gadgets_view(request) -> HttpResponse:
    """List and validate gadget definitions for interface administrators.

    A definition is a ``Djanki:Gadget-<name>`` page whose JSON names the script
    and style pages to inject. Every definition is shown, including one with a
    JSON or asset error, so an administrator can find and fix it. The page is
    restricted to ``core.edit_interface`` holders because it exposes the raw
    configuration and edit links for code-like content.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    if not can(request.user, "edit_interface"):
        return HttpResponseForbidden("You may not edit interface pages.")

    new_name = (request.GET.get("new") or "").strip().strip("-")
    if new_name:
        from django.http import HttpResponseRedirect

        safe = "".join(ch for ch in new_name if ch.isalnum() or ch in "-_")[:80]
        if safe:
            return HttpResponseRedirect(wiki_edit_url(f"Djanki:Gadget-{safe}"))
    rows = [
        {
            "name": definition.name,
            "title": definition.title,
            "description": definition.description,
            "default": definition.default,
            "targets": list(definition.targets),
            "scripts": [
                {"title": t, "url": wiki_edit_url(t if ":" in t else f"Djanki:{t}")}
                for t in definition.scripts
            ],
            "styles": [
                {"title": t, "url": wiki_edit_url(t if ":" in t else f"Djanki:{t}")}
                for t in definition.styles
            ],
            "errors": list(definition.errors),
            "valid": definition.valid,
            "edit_url": wiki_edit_url(f"Djanki:{definition.name}"),
        }
        for definition in gadget_definitions()
    ]
    return render(
        request,
        "webui/special/gadgets.html",
        {
            "rows": rows,
            "valid_count": sum(1 for row in rows if row["valid"]),
            "invalid_count": sum(1 for row in rows if not row["valid"]),
        },
    )


def all_messages_view(request) -> HttpResponse:
    """List interface keys, their defaults and any ``Djanki:``-namespace override."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    from django.conf import settings

    requested = (request.GET.get("lang") or "").strip()
    allowed = {code for code, _name in settings.LANGUAGES}
    language = (
        normalize_language(requested)
        if requested in allowed
        else normalize_language(get_language())
    )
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
            "languages": [
                {"code": code, "name": name, "selected": code == language}
                for code, name in settings.LANGUAGES
            ],
            "query": query,
            "query_prefix": f"q={quote(query)}&" if query else "",
            "page_obj": page_obj,
            "rows": page_obj.object_list,
            "can_edit": can_edit,
            "assets": assets,
            "sidebar_text": site_asset(SIDEBAR_KEY),
            "sidebar_status": sidebar_status(),
            "sidebar_edit_url": wiki_edit_url("Djanki:Sidebar"),
            "prev_label": ui("Previous"),
            "next_label": ui("Next"),
        },
    )
