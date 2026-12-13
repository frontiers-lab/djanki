"""Browser-facing special pages: index, listings and maintenance actions."""

from __future__ import annotations

import random
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from apps.interface.services.messages import ui
from apps.core.constants import SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    RedirectLoop,
)
from apps.core.models.link_binding import LinkBinding
from apps.core.namespaces import namespaces_info
from apps.core.permissions import can
from apps.core.selectors import visible_pages
from apps.core.services.nuke import nuke_delete, nuke_preview
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.core.services.xml_export import select_export_pages, stream_export
from apps.core.services.xml_import import import_xml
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
from apps.webui.forms import ExportForm, ImportForm, NukeForm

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


def special_nuke_view(request) -> HttpResponse:
    """Preview and run Nuke-style mass deletion (ADR 0043).

    A GET with a ``pattern`` renders matched pages with per-page skip reasons.
    A POST deletes either the checked ``page_ids`` (``scope=selected``) or every
    deletable preview match (``scope=all``) and renders the per-page outcome.
    The service enforces ``core.delete_page`` and all per-page checks again.
    """
    if not can(request.user, "delete"):
        return HttpResponseForbidden(ui("You may not delete pages."))

    preview = None
    result = None
    form = NukeForm(request.GET or None)

    if request.method == "POST":
        form = NukeForm(request.POST)
        if form.is_valid():
            page_ids: list[int] | None
            if request.POST.get("scope") == "all":
                page_ids = None
            else:
                selected_ids: list[int] = []
                for raw_page_id in request.POST.getlist("page_ids"):
                    try:
                        selected_ids.append(int(raw_page_id))
                    except (TypeError, ValueError):
                        continue
                page_ids = selected_ids
            try:
                result = nuke_delete(
                    pattern=form.cleaned_data["pattern"],
                    namespace=int(form.cleaned_data["namespace"]),
                    limit=form.cleaned_data.get("limit"),
                    performer=request.user,
                    reason=form.cleaned_data.get("reason", ""),
                    page_ids=page_ids,
                )
            except ContentValidationError as exc:
                form.add_error(None, exc.message)
            except PermissionDenied:
                return HttpResponseForbidden(ui("You may not delete pages."))
    elif request.GET.get("pattern") and form.is_valid():
        try:
            preview = nuke_preview(
                pattern=form.cleaned_data["pattern"],
                namespace=int(form.cleaned_data["namespace"]),
                limit=form.cleaned_data.get("limit"),
                performer=request.user,
            )
        except ContentValidationError as exc:
            form.add_error(None, exc.message)
        except PermissionDenied:
            return HttpResponseForbidden(ui("You may not delete pages."))

    return render(
        request,
        "webui/special/nuke.html",
        {"form": form, "preview": preview, "result": result},
    )


def special_export_view(request) -> HttpResponse | StreamingHttpResponse:
    """Render the export form or stream a MediaWiki XML document.

    The form is a GET form so an export is idempotent and needs no CSRF token.
    Selecting ``titles`` or ``prefix`` returns a streaming response containing only
    pages and revisions the caller may read; without a selection the form is
    rendered instead.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    form = ExportForm(request.GET or None)
    if request.GET and form.is_valid():
        try:
            selection = select_export_pages(
                user=request.user,
                titles=form.cleaned_data["titles"],
                prefix=form.cleaned_data.get("title_prefix") or None,
                namespace=int(form.cleaned_data["namespace"]),
                limit=form.cleaned_data.get("limit"),
            )
        except ContentValidationError as exc:
            form.add_error(None, exc.message)
            return render(request, "webui/special/export.html", {"form": form}, status=400)
        except PermissionDenied:
            return HttpResponseForbidden(ui("You may not read this wiki."))
        stream = stream_export(
            selection=selection,
            user=request.user,
            history=bool(form.cleaned_data.get("history")),
            base_url=request.build_absolute_uri("/"),
        )
        response = StreamingHttpResponse(
            stream,
            content_type="application/xml; charset=utf-8",
        )
        filename = f"djanki-export-{timezone.now():%Y%m%d%H%M%S}.xml"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        if selection.truncated:
            response["X-Djanki-Export-Truncated"] = "1"
        return response

    return render(request, "webui/special/export.html", {"form": form})


def special_import_view(request) -> HttpResponse:
    """Render the import form and import the latest revision of each uploaded page.

    A dry run reports ``would_create``/``would_update`` rows without writing. A
    real run writes each page through the ordinary page service, so per-page edit
    permission, protection, blocks and hooks still apply, and records one
    ``import.completed`` operation event with counts only.
    """
    if not can(request.user, "import"):
        return HttpResponseForbidden(ui("You may not import pages."))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    form = ImportForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        uploaded = form.cleaned_data["file"]
        try:
            result = import_xml(
                data=uploaded.read(),
                performer=request.user,
                conflict=form.cleaned_data["conflict"],
                assign_free_titles=bool(form.cleaned_data.get("assign_free_titles")),
                dry_run=bool(form.cleaned_data.get("dry_run")),
            )
        except ContentValidationError as exc:
            form.add_error("file", exc.message)
        except PermissionDenied:
            return HttpResponseForbidden(ui("You may not import pages."))
        else:
            if not result.dry_run:
                record_operation(
                    event="import.completed",
                    target_type="import",
                    target_id=None,
                    actor=request.user,
                    target_title=uploaded.name or "",
                    details={
                        "pages": len(result.pages),
                        "created": result.created_count,
                        "updated": result.updated_count,
                        "skipped": result.skipped_count,
                        "errors": result.error_count,
                        "conflict": result.conflict,
                        "assign_free_titles": result.assign_free_titles,
                    },
                )

    status = 400 if request.method == "POST" and not form.is_valid() else 200
    if request.method == "POST" and form.is_valid() and result is None:
        status = 400
    return render(
        request,
        "webui/special/import.html",
        {"form": form, "result": result},
        status=status,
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
