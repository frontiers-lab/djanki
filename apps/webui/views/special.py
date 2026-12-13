"""Browser-facing special pages: index, listings and maintenance actions."""

from __future__ import annotations

import random
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.contrib import messages
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.interface.services.messages import ui
from apps.core.constants import SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    InvalidTitle,
    PageNotFound,
    RedirectLoop,
)
from apps.core.models.link_binding import LinkBinding
from apps.core.namespaces import namespaces_info
from apps.core.permissions import can
from apps.core.selectors import visible_pages
from apps.core.services.interwiki import (
    add_interwiki_prefix,
    delete_interwiki_prefix,
    get_interwiki_prefix,
    list_interwiki_prefixes,
    update_interwiki_prefix,
)
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.file.models.usage import FileUsageBinding
from apps.property.models.category import CategoryBinding
from apps.special.services.catalog.logs import (
    get_log_listing,
    log_nav_entries,
    log_tab_links,
)
from apps.special.services.catalog.pages import category_tree_nodes
from apps.special.services.catalog.system import statistics_context, version_context
from apps.special.services.cells import page_url
from apps.special.services.listings import (
    get_listing,
    listing_sections,
    resolve_params,
    section_label,
    translate_listing,
)
from apps.special.services.maintenance import MAINTENANCE_ACTIONS
from apps.special.services.operations import record_operation
from apps.special.services.visibility import apply_visibility
from apps.template.models.binding import TemplateBinding
from apps.webui.forms import InterwikiPrefixForm

PAGE_SIZE = 50
"""Rows per page in the generic listing view."""


def special_index_view(request) -> HttpResponse:
    """Render the index of special pages."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    sections = [
        (
            section_label(section),
            tuple(translate_listing(listing) for listing in listings),
        )
        for section, listings in listing_sections()
    ]
    return render(
        request,
        "webui/special/index.html",
        {
            "sections": sections,
            "logs": log_nav_entries(),
            "maintenance_url": reverse("wiki-special-maintenance"),
        },
    )


def _render_listing(request, entry, *, log_type: str | None = None) -> HttpResponse:
    """Render one listing with permission checks, pagination and optional log tabs."""
    entry = translate_listing(entry)
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    if entry.required_action and not can(request.user, entry.required_action):
        return HttpResponseForbidden(ui("You may not view this listing."))

    params = resolve_params(entry, request.GET)
    page_obj = Paginator(entry.source(request, params), PAGE_SIZE).get_page(request.GET.get("page"))
    objects = list(page_obj)
    if entry.decorate is not None:
        entry.decorate(request, objects)
    rows = [
        [
            {**cell, "kind": column.kind, "label": column.label}
            for cell, column in zip(entry.row(obj, request.user), entry.columns)
        ]
        for obj in objects
    ]
    query = urlencode({key: value for key, value in params.items() if value})
    log_tabs = log_tab_links(log_type) if log_type is not None or entry.slug == "log" else None
    return render(
        request,
        "webui/special/list.html",
        {
            "listing": entry,
            "columns": entry.columns,
            "rows": rows,
            "page_obj": page_obj,
            "page_query": f"&{query}" if query else "",
            "log_tabs": log_tabs,
            "param_inputs": [
                {"name": param.name, "label": param.label, "value": params[param.name]}
                for param in entry.params
            ],
        },
    )


def special_listing_view(request, listing: str) -> HttpResponse:
    """Render one registered listing with pagination and read checks."""
    entry = get_listing(listing)
    if entry is None:
        raise Http404
    return _render_listing(request, entry)


def special_log_view(request, log_type: str) -> HttpResponse:
    """Render one dedicated MediaWiki-style log page, or 404 for unknown types."""
    entry = get_log_listing(log_type)
    if entry is None:
        raise Http404
    return _render_listing(request, entry, log_type=log_type)


def special_random_view(request) -> HttpResponse:
    """Redirect to a random visible page."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    queryset = visible_pages(request.user)
    count = queryset.count()
    if count == 0:
        raise Http404
    page = queryset[random.randrange(count)]
    title = page.primary_title
    if not title:
        raise Http404
    return HttpResponseRedirect(page_url(page.namespace, title))


def special_page_info_view(request) -> HttpResponse:
    """Render a page's metadata summary from projections."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    title = (request.GET.get("title") or "").strip()
    context: dict[str, object] = {"title": title, "page": None}
    if title:
        try:
            resolution = resolve_title(title)
        except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
            raise Http404 from exc
        page = resolution.page
        if not can(request.user, "read", page):
            raise Http404
        revision = page.current_revision
        main = get_revision_state(revision)[SlotRole.MAIN] if revision is not None else None
        context.update(
            {
                "page": page,
                "size": main.size if main is not None else 0,
                "protections": [row for row in page.protections.all() if row.is_active],
                "categories": [
                    binding.display_title
                    for binding in CategoryBinding.objects.filter(
                        page=page, released_at__isnull=True
                    )
                ],
                "templates": [
                    binding.display_title
                    for binding in TemplateBinding.objects.filter(source_page=page)
                ],
                "files": [
                    binding.display_title
                    for binding in FileUsageBinding.objects.filter(
                        page=page, released_at__isnull=True
                    )
                ],
                "outbound_links": LinkBinding.objects.filter(
                    source_page=page,
                    kind=LinkBinding.KIND_LINK,
                    released_at__isnull=True,
                ).count(),
                "inbound_links": (
                    apply_visibility(
                        request.user,
                        LinkBinding.objects.filter(
                            kind=LinkBinding.KIND_LINK,
                            namespace=page.namespace,
                            normalized_title=page.canonical_title_key,
                            released_at__isnull=True,
                            source_page__is_deleted=False,
                        ),
                        lookup="source_page",
                    ).count()
                    if page.canonical_title_key
                    else 0
                ),
            }
        )
    return render(request, "webui/special/page_info.html", context)


def special_category_tree_view(request) -> HttpResponse:
    """Render the category tree."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(
        request,
        "webui/special/category_tree.html",
        {"nodes": category_tree_nodes(request.user)},
    )


def special_statistics_view(request) -> HttpResponse:
    """Render site-wide counts."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(request, "webui/special/statistics.html", statistics_context())


def special_version_view(request) -> HttpResponse:
    """Render runtime and application versions."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(request, "webui/special/version.html", version_context())


def special_namespaces_view(request) -> HttpResponse:
    """Render the configured namespace registry."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(
        request,
        "webui/special/namespaces.html",
        {"namespaces": namespaces_info()},
    )


def special_maintenance_view(request) -> HttpResponse:
    """Render the maintenance-actions index."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(
        request,
        "webui/special/action.html",
        {"actions": list(MAINTENANCE_ACTIONS.values())},
    )


def special_action_view(request, action: str) -> HttpResponse:
    """Run one maintenance action, in check or run mode."""
    definition = MAINTENANCE_ACTIONS.get(action)
    if definition is None:
        raise Http404
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not can(request.user, "import"):
        return HttpResponseForbidden(ui("You may not run maintenance actions."))

    mode = request.POST.get("mode", "run")
    if mode not in {"check", "run"}:
        return HttpResponseBadRequest(ui("mode must be 'check' or 'run'."))
    check_only = mode == "check"
    if mode == "run" and definition.requires_confirm and request.POST.get("confirm") != "yes":
        return HttpResponseBadRequest(ui("Confirmation is required: pass confirm=yes."))

    report = definition.run(check_only)
    if not check_only:
        record_operation(
            event=definition.event,
            target_type="maintenance",
            target_id=None,
            actor=request.user,
            target_title=definition.label,
            details=report,
        )
    return render(
        request,
        "webui/special/action.html",
        {
            "actions": list(MAINTENANCE_ACTIONS.values()),
            "result": report,
            "result_action": definition,
            "check_only": check_only,
        },
    )


def special_interwiki_view(request) -> HttpResponse:
    """List, add, update and delete interwiki prefixes.

    The listing needs only the read right. Every mutation requires
    ``core.edit_interface``; the service enforces the same permission again and
    records each write in the unified operation log.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    can_manage = can(request.user, "edit_interface")
    form = InterwikiPrefixForm()

    if request.method == "POST":
        if not can_manage:
            return HttpResponseForbidden(ui("You may not edit interface configuration."))
        action = (request.POST.get("action") or "save").strip()
        if action == "delete":
            try:
                delete_interwiki_prefix(
                    request.POST.get("interwiki_prefix", ""), actor=request.user
                )
            except ContentValidationError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, ui("The interwiki prefix was deleted."))
            return redirect(reverse("wiki-special-interwiki"))

        form = InterwikiPrefixForm(request.POST)
        if form.is_valid():
            prefix = form.cleaned_data["interwiki_prefix"]
            url_template = form.cleaned_data["url_template"]
            language = form.cleaned_data["language"]
            is_local = form.cleaned_data["is_local"]
            try:
                if get_interwiki_prefix(prefix) is None:
                    add_interwiki_prefix(
                        prefix=prefix,
                        url_template=url_template,
                        is_local=is_local,
                        language=language,
                        actor=request.user,
                    )
                else:
                    update_interwiki_prefix(
                        prefix,
                        url_template=url_template,
                        is_local=is_local,
                        language=language,
                        actor=request.user,
                    )
            except ContentValidationError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, ui("The interwiki prefix was saved."))
                return redirect(reverse("wiki-special-interwiki"))

    return render(
        request,
        "webui/special/interwiki.html",
        {
            "rows": list_interwiki_prefixes(),
            "form": form,
            "can_manage": can_manage,
        },
    )
