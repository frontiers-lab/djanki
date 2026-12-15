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
    StreamingHttpResponse,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from apps.interface.services.messages import ui
from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    DomainError,
    InvalidRevisionSlug,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    RedirectLoop,
    RevisionNotFound,
)
from apps.core.models.link_binding import LinkBinding
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.core.namespaces import CATEGORY, namespace_name, namespaces_info
from apps.core.permissions import can, can_review_suppressed
from apps.core.selectors import page_history, visible_pages, watcher_count
from apps.core.services.diff import diff_revisions
from apps.core.titles import normalize_title
from apps.core.services.interwiki import (
    add_interwiki_prefix,
    delete_interwiki_prefix,
    get_interwiki_prefix,
    interwiki_render_map,
    list_interwiki_prefixes,
    update_interwiki_prefix,
)
from apps.core.services.moves import merge_history
from apps.core.services.nuke import nuke_delete, nuke_preview
from apps.core.services.parser import render_markdown_text, render_wikitext
from apps.core.services.replace_text import preview_text, replace_text
from apps.core.services.revisions import get_revision_state, resolve_revision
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
    param_choices,
    resolve_params,
    section_label,
    translate_listing,
)
from apps.special.services.maintenance import MAINTENANCE_ACTIONS, queue_status
from apps.special.services.operations import record_operation
from apps.special.services.visibility import apply_visibility
from apps.api.mediawiki.serializers import MediaWikiActionSerializer
from apps.file.services.files import image_render_maps
from apps.template.models.binding import TemplateBinding
from apps.template.services.transclusion import (
    expand_templates,
    expand_templates_with_tracking,
)
from apps.webui.forms import (
    ComparePagesForm,
    ExpandTemplatesForm,
    ExportForm,
    ImportForm,
    InterwikiPrefixForm,
    MergeHistoryForm,
    MergeHistoryLookupForm,
    NukeForm,
    PurgeForm,
    ReplaceTextForm,
)
from apps.webui.templatetags.webui_tags import diff_rows
from common.zh_variant import convert_markup, variant_for_request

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
                {
                    "name": param.name,
                    "label": param.label,
                    "value": params[param.name],
                    "choices": param_choices(param),
                }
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


def _random_page_redirect(request, queryset) -> HttpResponse:
    """Redirect to a random page from a ready-filtered queryset, or 404."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    count = queryset.count()
    if count == 0:
        raise Http404
    page = queryset[random.randrange(count)]
    title = page.primary_title
    if not title:
        raise Http404
    return HttpResponseRedirect(page_url(page.namespace, title))


def special_random_view(request) -> HttpResponse:
    """Redirect to a random visible page."""
    return _random_page_redirect(request, visible_pages(request.user))


def special_random_in_category_view(request) -> HttpResponse:
    """Redirect to a random visible page in the requested category."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    raw = (request.GET.get("category") or "").strip()
    if not raw:
        raise Http404
    try:
        normalized = normalize_title(raw, CATEGORY)
    except InvalidTitle as exc:
        raise Http404 from exc
    member_ids = CategoryBinding.objects.filter(
        namespace=CATEGORY,
        normalized_title=normalized.key,
        released_at__isnull=True,
    ).values("page_id")
    return _random_page_redirect(
        request,
        visible_pages(request.user).filter(pk__in=member_ids),
    )


def special_random_in_namespace_view(request) -> HttpResponse:
    """Redirect to a random visible page in the requested namespace."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    raw = (request.GET.get("namespace") or "0").strip()
    if not raw.isdigit():
        raise Http404
    return _random_page_redirect(
        request,
        visible_pages(request.user).filter(namespace=int(raw)),
    )


def special_random_redirect_view(request) -> HttpResponse:
    """Redirect to a random visible redirect page, optionally by namespace."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    queryset = visible_pages(request.user).filter(
        redirect_target__isnull=False,
        redirect_target__is_deleted=False,
    )
    raw = (request.GET.get("namespace") or "").strip()
    if raw:
        if not raw.isdigit():
            raise Http404
        queryset = queryset.filter(namespace=int(raw))
    queryset = apply_visibility(request.user, queryset, lookup="redirect_target")
    return _random_page_redirect(request, queryset)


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
                "watchers": watcher_count(page),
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


def special_cite_this_page_view(request) -> HttpResponse:
    """Render citation snippets for one page (MediaWiki ``Special:CiteThisPage``).

    ``page`` or ``title`` selects the page and the optional ``id`` is an oldid
    (a global revid or a ``p{page_id}-r{number}`` slug) used for the permalink and
    the cited revision. Read permission is required; a missing, deleted,
    suppressed or hidden page renders the form with a clear 404 message instead
    of leaking its content. Every snippet is plain text escaped by the template.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    requested = (request.GET.get("page") or request.GET.get("title") or "").strip()
    oldid = (request.GET.get("id") or "").strip()
    site_name = SiteConfig.get_solo().site_name
    context: dict[str, object] = {
        "title": requested,
        "page": None,
        "snippets": [],
        "site_name": site_name,
    }

    page = None
    revision = None
    if oldid:
        try:
            revision = resolve_revision(oldid)
        except (InvalidRevisionSlug, RevisionNotFound):
            revision = None
        if revision is not None:
            page = revision.page
    elif requested:
        try:
            page = resolve_title(requested).page
        except (InvalidTitle, PageNotFound, RedirectLoop):
            page = None

    if page is None:
        context["error"] = gettext("No page has that title.")
        return render(request, "webui/special/cite_this_page.html", context, status=404)

    if page.is_deleted or not can(request.user, "read", page):
        context["error"] = gettext("No page has that title.")
        return render(request, "webui/special/cite_this_page.html", context, status=404)

    if revision is None:
        revision = page.current_revision
    if (
        revision is None
        or revision.page_id != page.pk
        or revision.deleted
        or (revision.suppressed and not can_review_suppressed(request.user))
    ):
        context["error"] = gettext("No revision is available for this page.")
        return render(request, "webui/special/cite_this_page.html", context, status=404)

    display_title = _cite_display_title(page)
    retrieved = timezone.localdate().isoformat()
    permalink = request.build_absolute_uri(reverse("wiki-revision", kwargs={"lookup": revision.pk}))
    context.update(
        {
            "page": page,
            "page_title": display_title,
            "revision_id": revision.pk,
            "permalink": permalink,
            "retrieved": retrieved,
            "snippets": [
                {
                    "label": gettext("Plain text"),
                    "text": (
                        f"{display_title}. {site_name}. Retrieved {retrieved}, from {permalink}"
                    ),
                },
                {
                    "label": gettext("Wiki markup"),
                    "text": (
                        f"''[[{display_title}]]''. Retrieved {retrieved}, "
                        f"from {site_name}. {permalink}"
                    ),
                },
                {
                    "label": gettext("Permalink"),
                    "text": (
                        f"{display_title} (revision {revision.pk}). {site_name}. "
                        f"Retrieved {retrieved}, from {permalink}"
                    ),
                },
            ],
        }
    )
    return render(request, "webui/special/cite_this_page.html", context)


def _cite_display_title(page: Page) -> str:
    """Return ``page``'s namespace-prefixed primary title for citations."""
    title = page.primary_title
    if not title:
        return f"Page {page.pk}"
    prefix = namespace_name(page.namespace)
    return f"{prefix}:{title}" if prefix else title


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
    return render(request, "webui/special/version.html", version_context(request.user))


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
        {
            "actions": list(MAINTENANCE_ACTIONS.values()),
            "queue": queue_status() if can(request.user, "import") else None,
        },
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


def special_replace_text_view(request) -> HttpResponse:
    """Preview and apply literal or regular-expression replacements (ADR 0066).

    The form is a CSRF-protected POST. ``dry_run`` (checked by default) renders the
    matched pages and a context excerpt without writing; unchecking it applies the
    replacement to every matched page the caller may edit. Each page is rewritten
    through the ordinary edit service, so protection, blocks, blacklists, hooks,
    tags and ``base_revid`` conflicts behave like a normal edit. The service
    enforces ``core.edit_page`` and the same page/match bounds again.
    """
    if not can(request.user, "edit"):
        return HttpResponseForbidden(ui("You may not edit pages."))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    form = ReplaceTextForm(request.POST or None)
    preview = None
    result = None
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        namespace = int(data["namespace"]) if data.get("namespace") else None
        try:
            selected_ids = [
                int(value) for value in request.POST.getlist("page_ids") if value.isdigit()
            ]
            if data.get("dry_run") and not selected_ids:
                preview = preview_text(
                    search=data["search"],
                    replacement=data.get("replacement", ""),
                    performer=request.user,
                    namespace=namespace,
                    category=data.get("category") or None,
                    regex=bool(data.get("regex")),
                    case_sensitive=bool(data.get("case_sensitive")),
                    limit=data.get("limit"),
                )
            else:
                result = replace_text(
                    search=data["search"],
                    replacement=data.get("replacement", ""),
                    performer=request.user,
                    namespace=namespace,
                    category=data.get("category") or None,
                    regex=bool(data.get("regex")),
                    case_sensitive=bool(data.get("case_sensitive")),
                    limit=data.get("limit"),
                    summary=data.get("summary", ""),
                    minor=bool(data.get("minor")),
                    tags=data.get("tags") or None,
                    page_ids=selected_ids or None,
                )
        except ContentValidationError as exc:
            form.add_error(None, exc.message)
        except PermissionDenied:
            return HttpResponseForbidden(ui("You may not edit pages."))

    status = 400 if request.method == "POST" and not form.is_valid() else 200
    if request.method == "POST" and form.is_valid() and preview is None and result is None:
        status = 400
    return render(
        request,
        "webui/special/replace_text.html",
        {"form": form, "preview": preview, "result": result},
        status=status,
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
            "queue": queue_status(),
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


def _readable_page(user, title: str) -> Page | None:
    """Resolve ``title`` to a page the caller may read, or return ``None``."""
    try:
        page = resolve_title(title).page
    except (InvalidTitle, PageNotFound, RedirectLoop):
        return None
    if page.is_deleted or not can(user, "read", page):
        return None
    return page


def special_merge_history_view(request) -> HttpResponse:
    """Merge a source page's older history into a destination page.

    ``GET`` with ``source`` and ``destination`` shows the source's movable
    revisions (every revision older than its current one). ``POST`` moves the
    chosen prefix through :func:`apps.core.services.moves.merge_history`, which
    re-parents the revisions, keeps the destination's current content and
    soft-deletes the source. Both the delete right and edit rights are enforced
    by the service; the view requires ``core.delete_page`` up front so a reader
    cannot probe source histories.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    if not can(request.user, "delete"):
        return HttpResponseForbidden(ui("You may not merge page histories."))

    source: Page | None = None
    destination: Page | None = None
    revision_page = None
    pagination_query = ""
    lookup = MergeHistoryLookupForm()
    merge_form = None
    error: str | None = None
    status = 200

    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    if request.method == "POST":
        merge_form = MergeHistoryForm(request.POST)
        source = _readable_page(request.user, request.POST.get("source", ""))
        destination = _readable_page(request.user, request.POST.get("destination", ""))
        if source is None or destination is None:
            merge_form.add_error(None, gettext("Both pages must exist and be readable."))
            status = 404
        elif merge_form.is_valid():
            try:
                result = merge_history(
                    source_page_id=source.pk,
                    destination_page_id=destination.pk,
                    cutoff_revid=int(merge_form.cleaned_data["cutoff_revid"]),
                    author=request.user,
                    base_revid=int(merge_form.cleaned_data["base_revid"]),
                    reason=merge_form.cleaned_data.get("reason", ""),
                ).value
            except PermissionDenied:
                return HttpResponseForbidden(ui("You may not merge page histories."))
            except DomainError as exc:
                merge_form.add_error(None, exc.message)
                status = exc.http_status
            else:
                messages.success(
                    request,
                    gettext("Merged %(count)d revisions into %(title)s.")
                    % {
                        "count": result.revisions_moved,
                        "title": _cite_display_title(result.page),
                    },
                )
                return redirect(
                    reverse("wiki-history", kwargs={"title": _cite_display_title(result.page)})
                )
    else:
        lookup = MergeHistoryLookupForm(request.GET or None)
        if request.GET and lookup.is_valid():
            source = _readable_page(request.user, lookup.cleaned_data["source"])
            destination = _readable_page(request.user, lookup.cleaned_data["destination"])
            if source is None or destination is None:
                error = gettext("Both pages must exist and be readable.")

    if source is not None:
        # The source's current revision always stays put; only older revisions
        # are movable, so the source can still be soft-deleted afterwards.
        # Suppressed rows stay out of the listing unless the caller may review
        # them, matching the history view.
        history = (
            page_history(source)
            .exclude(pk=source.current_revision_id)
            .prefetch_related(None)
            .reverse()
        )
        if not can_review_suppressed(request.user):
            history = history.filter(suppressed=False)
        revision_page = Paginator(history, PAGE_SIZE).get_page(request.GET.get("page"))
        if destination is not None:
            pagination_query = urlencode(
                {
                    "source": _cite_display_title(source),
                    "destination": _cite_display_title(destination),
                }
            )

    return render(
        request,
        "webui/special/merge_history.html",
        {
            "lookup": lookup,
            "merge_form": merge_form,
            "source": source,
            "destination": destination,
            "source_title": _cite_display_title(source) if source is not None else "",
            "destination_title": (
                _cite_display_title(destination) if destination is not None else ""
            ),
            "revision_page": revision_page,
            "pagination_query": pagination_query,
            "error": error,
        },
        status=status,
    )


def _side_by_side_rows(unified: str) -> list[dict[str, str]]:
    """Split a unified diff into old and new columns.

    Removed lines appear only in the old column, added lines only in the new
    column, and hunk headers/context appear in both so the two sides stay aligned.
    """
    rows: list[dict[str, str]] = []
    for row in diff_rows(unified):
        kind = row["kind"]
        text = row["text"]
        rows.append(
            {
                "kind": kind,
                "old": "" if kind == "add" else text,
                "new": "" if kind == "del" else text,
            }
        )
    return rows


def _compare_revision(user, page_title: str, revision_lookup: str) -> Revision:
    """Resolve one comparison side to a readable, non-suppressed revision.

    Raises:
        ValueError: With a user-facing message when the side does not resolve or
            the caller may not read it.
    """
    revision: Revision | None
    if revision_lookup:
        try:
            revision = resolve_revision(revision_lookup)
        except (InvalidRevisionSlug, RevisionNotFound) as exc:
            raise ValueError(gettext("That revision does not exist.")) from exc
    else:
        try:
            page = resolve_title(page_title).page
        except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
            raise ValueError(gettext("No page has that title.")) from exc
        revision = page.current_revision
    if revision is None:
        raise ValueError(gettext("The selected page has no revision."))

    page = revision.page
    if page.is_deleted or not can(user, "read", page):
        raise ValueError(gettext("No page has that title."))
    if revision.deleted:
        raise ValueError(gettext("That revision is not available."))
    if revision.suppressed and not can_review_suppressed(user):
        raise ValueError(gettext("That revision is not available."))
    return revision


def special_compare_pages_view(request) -> HttpResponse:
    """Compare two pages or revisions side by side.

    Each side is a title (its current revision) or an explicit revid/slug. The
    page renders the main-slot unified diff produced by
    :func:`apps.core.services.diff.diff_revisions` as two aligned columns, and
    checks read permission and revision visibility for both sides.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))

    form = ComparePagesForm(request.GET or None)
    context: dict[str, object] = {
        "form": form,
        "rows": [],
        "old_revision": None,
        "new_revision": None,
        "old_title": "",
        "new_title": "",
        "error": None,
    }
    if not request.GET:
        return render(request, "webui/special/compare_pages.html", context)

    status = 200
    if not form.is_valid():
        context["error"] = gettext("Choose two pages or revisions to compare.")
        status = 400
    else:
        cleaned = form.cleaned_data
        try:
            old_revision = _compare_revision(
                request.user, cleaned.get("page1", ""), cleaned.get("rev1", "")
            )
            new_revision = _compare_revision(
                request.user, cleaned.get("page2", ""), cleaned.get("rev2", "")
            )
        except ValueError as exc:
            context["error"] = str(exc)
            status = 404
        else:
            diff = diff_revisions(old_revision, new_revision)
            main_slot = diff["slots"].get(SlotRole.MAIN, {})
            unified = convert_markup(main_slot.get("unified", ""), variant_for_request(request))
            context.update(
                {
                    "old_revision": old_revision,
                    "new_revision": new_revision,
                    "old_title": _cite_display_title(old_revision.page),
                    "new_title": _cite_display_title(new_revision.page),
                    "rows": _side_by_side_rows(unified),
                }
            )
    return render(request, "webui/special/compare_pages.html", context, status=status)


def special_expand_templates_view(request) -> HttpResponse:
    """Expand templates in submitted wikitext without writing a revision.

    The form is a POST-only write-shaped action even though it persists nothing,
    so drafts are not placed in URLs. Expansion is bounded by the transclusion
    service's expansion, output-size and wall-clock budgets and by the form's
    input-size cap.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    form = ExpandTemplatesForm(request.POST or None)
    expanded = None
    status = 200
    if request.method == "POST":
        if form.is_valid():
            expanded = expand_templates_with_tracking(
                form.cleaned_data.get("text", ""),
                user=request.user,
                context_title=form.cleaned_data.get("title") or None,
            )
        else:
            status = 400
    return render(
        request,
        "webui/special/expand_templates.html",
        {"form": form, "expanded": expanded},
        status=status,
    )


def _rerender_page(page: Page, user) -> None:
    """Rebuild a page's current rendered output and discard it.

    Djanki has no persistent page render cache yet (only the per-transaction
    parser memo and the interface-message cache), so "purging" is a best-effort
    re-render that proves the current revision still renders and warms any
    implementation-level memo. The result is intentionally not stored.
    """
    revision = page.current_revision
    if revision is None:
        return
    main_slot = get_revision_state(revision)[SlotRole.MAIN]
    text = expand_templates(
        main_slot.text,
        user=user,
        context_title=_cite_display_title(page),
    )
    images, _media_map = image_render_maps(text)
    if main_slot.content_model == ContentModel.MARKDOWN:
        render_markdown_text(text, image_map=images)
    elif main_slot.content_model == ContentModel.WIKITEXT:
        render_wikitext(text, image_map=images, interwiki_map=interwiki_render_map())


def special_purge_view(request) -> HttpResponse:
    """Re-render one page and report that no persistent render cache exists.

    A ``POST`` resolves the page, rebuilds its rendered output through the same
    parser and template path as a read, and discards it. There is no page render
    cache to invalidate yet, which the response states explicitly.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    form = PurgeForm(request.POST or None)
    page: Page | None = None
    status = 200
    if request.method == "POST":
        if form.is_valid():
            try:
                page = resolve_title(form.cleaned_data["title"]).page
            except (InvalidTitle, PageNotFound, RedirectLoop):
                page = None
            if page is None or page.is_deleted or not can(request.user, "read", page):
                return render(
                    request,
                    "webui/special/purge.html",
                    {"form": form, "page": None, "error": gettext("No page has that title.")},
                    status=404,
                )
            _rerender_page(page, request.user)
        else:
            status = 400
    return render(
        request,
        "webui/special/purge.html",
        {
            "form": form,
            "page": page,
            "page_title": _cite_display_title(page) if page is not None else "",
            "error": None,
        },
        status=status,
    )


def _api_help_context() -> dict[str, object]:
    """Return the declared MediaWiki action API modules for Special:ApiHelp.

    The lists come from ``MediaWikiActionSerializer`` so this page cannot drift
    from the adapter's actual accepted actions, query props, list modules and
    meta modules.
    """
    action_field = MediaWikiActionSerializer().fields["action"]
    choices = getattr(action_field, "choices", {})
    return {
        "actions": sorted(str(choice) for choice in choices),
        "props": sorted(MediaWikiActionSerializer.SUPPORTED_PROPS),
        "revision_props": sorted(MediaWikiActionSerializer.SUPPORTED_RVPROPS),
        "info_props": sorted(MediaWikiActionSerializer.SUPPORTED_INPROPS),
        "paraminfo_modules": sorted(
            __import__("apps.api.mediawiki.views", fromlist=["PARAMINFO_MODULES"]).PARAMINFO_MODULES
        ),
        "page_image_props": sorted(MediaWikiActionSerializer.SUPPORTED_PIPROPS),
        "meta_modules": sorted(MediaWikiActionSerializer.SUPPORTED_METAS),
        "list_modules": sorted(MediaWikiActionSerializer.SUPPORTED_LISTS),
        "tag_props": sorted(MediaWikiActionSerializer.SUPPORTED_TGPROPS),
        "docs_url": reverse("api-docs"),
    }


def special_api_help_view(request) -> HttpResponse:
    """Render a readable summary of the implemented MediaWiki action API."""
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    return render(request, "webui/special/api_help.html", _api_help_context())
