"""Browser-facing page rendering, editing and canonical redirects."""

import copy

from django.conf import settings
from django.contrib import messages
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponsePermanentRedirect,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import escape
from django.utils.translation import get_language, gettext
from django.views.decorators.http import require_POST

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    DomainError,
    EditConflict,
    InactiveTag,
    InvalidRevisionSlug,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    RedirectLoop,
    RevisionNotFound,
    TitleConflict,
    UnknownTag,
)
from apps.core.namespaces import (
    CATEGORY,
    FILE,
    MEDIAWIKI,
    MODULE,
    TEMPLATE,
    USER_TALK,
    namespace_name,
)
from apps.core.permissions import can, can_review_suppressed
from apps.core.selectors import find_deleted_page
from apps.core.services.content import copy_properties
from apps.core.services.diff import diff_revisions
from apps.core.services.moves import move_page
from apps.core.services.interwiki import interwiki_render_map
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.parser import render_markdown_text, render_wikitext
from apps.core.services.protection import protect_page
from apps.core.services.revisions import get_revision_state, resolve_revision
from apps.core.services.tags import parse_tag_names
from apps.core.services.titles import resolve_title
from apps.core.titles import normalize_title
from apps.file.exceptions import FileConflict
from apps.file.services.description import build_file_properties
from apps.file.services.files import image_render_maps, upload_file
from apps.property.constants import system_hidden_category_keys
from apps.property.selectors import (
    HIDDEN_CATEGORY_MAGIC_WORD,
    category_members,
    hidden_category_keys,
)
from apps.user.services.watchlist import is_watching, unwatch_page, watch_page
from apps.template.services.templatedata import (
    InvalidTemplateData,
    PARAM_TYPES,
    parse_templatedata,
    set_templatedata,
    strip_templatedata,
    summarize_templatedata,
)
from apps.template.services.transclusion import expand_templates

from apps.interface.services.messages import ui
from apps.webui.captcha import (
    captcha_enabled,
    captcha_question,
    validate_captcha_form,
)
from apps.webui.forms import (
    CreatePageForm,
    DeletePageForm,
    EditPageForm,
    MovePageForm,
    PropertiesForm,
    ProtectPageForm,
    TemplateDataForm,
    UndeletePageForm,
    UploadFileForm,
)
from apps.webui.links import (
    wiki_edit_url,
    wiki_move_url,
    wiki_properties_url,
    wiki_templatedata_url,
)
from apps.webui.seo import article_json_ld, plain_text_summary
from apps.webui.watch_expiry import expiry_from_request
from common.hooks import apply_filters
from common.zh_variant import convert_html, convert_markup, variant_for_request


def page_view(request, title: str) -> HttpResponse:
    """Render a page, with MediaWiki-style ``?action=`` compatibility dispatch."""
    action = request.GET.get("action")
    if action in (None, "", "view"):
        action = None
    if action == "edit":
        return edit_view(request, title)
    if action == "history":
        from apps.webui.views.navigation import history_view

        return history_view(request, title)
    if action == "watch":
        return watch_view(request, title)
    if action:
        raise Http404
    try:
        resolution = resolve_title(title)
    except PageNotFound as exc:
        file_response = _file_view(request, title)
        if file_response is not None:
            return file_response
        try:
            normalized = normalize_title(title)
        except InvalidTitle:
            raise Http404 from exc
        if normalized.namespace == FILE or not can(request.user, "read"):
            raise Http404 from exc
        deleted_binding = _restorable_deleted_binding(request.user, title)
        if deleted_binding is not None:
            return render(
                request,
                "webui/missing.html",
                {
                    "title": normalized.full_title,
                    "edit_url": wiki_edit_url(normalized.full_title),
                    "can_edit": can(request.user, "edit"),
                    "undelete_url": reverse(
                        "wiki-undelete",
                        kwargs={
                            "title": _full_title(
                                deleted_binding.namespace,
                                deleted_binding.display_title,
                            )
                        },
                    ),
                },
                status=404,
            )
        if normalized.namespace == CATEGORY:
            from apps.webui.views.navigation import category_view

            return category_view(request, normalized)
        return render(
            request,
            "webui/missing.html",
            {
                "title": normalized.full_title,
                "edit_url": wiki_edit_url(normalized.full_title),
                "can_edit": can(request.user, "edit"),
            },
            status=404,
        )
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404

    diff_value = request.GET.get("diff")
    if diff_value:
        return _diff_view(request, page, request.GET.get("oldid"), diff_value)

    oldid = request.GET.get("oldid")
    if oldid:
        try:
            target_revision = resolve_revision(oldid)
        except (InvalidRevisionSlug, RevisionNotFound) as exc:
            raise Http404 from exc
        if target_revision.page_id != page.pk:
            raise Http404
        if target_revision.suppressed and not can_review_suppressed(request.user):
            raise Http404
        return HttpResponseRedirect(reverse("wiki-revision", kwargs={"lookup": oldid}))

    if resolution.is_alias or resolution.is_redirect:
        canonical_path = reverse(
            "wiki-page",
            kwargs={
                "title": _full_title(
                    resolution.canonical_binding.namespace,
                    resolution.canonical_binding.display_title,
                )
            },
        )
        return HttpResponsePermanentRedirect(canonical_path)

    revision = page.current_revision
    if revision is None:
        raise Http404
    state = get_revision_state(revision)
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if page.namespace == FILE:
        return _file_page_response(request, page, revision, state, canonical_title)

    main_slot = state[SlotRole.MAIN]
    media_map: dict[str, dict[str, str]] = {}
    variant = variant_for_request(request)
    templatedata = None
    templatedata_error = ""
    render_source = main_slot.text
    if page.namespace == TEMPLATE:
        # TemplateData is inert metadata: parse it for the sidebar summary and keep
        # its JSON out of the rendered page and the template expander.
        try:
            templatedata = parse_templatedata(main_slot.text)
        except InvalidTemplateData as exc:
            templatedata_error = exc.message
        render_source = strip_templatedata(main_slot.text)
    templatedata_summary = (
        summarize_templatedata(templatedata)
        if templatedata is not None
        else {"description": "", "params": []}
    )
    if page.namespace == MODULE:
        # Module pages hold Lua source: never transclude, convert or render it.
        content = f"<pre><code>{escape(main_slot.text)}</code></pre>"
    else:
        main_text = expand_templates(
            render_source,
            user=request.user,
            context_title=canonical_title,
        )
        images, media_map = image_render_maps(main_text)
        # Convert visible source (including -{...}- rules) before rendering, then
        # convert the rendered text nodes so plugin output is covered too. Link
        # targets and attributes are protected by both passes.
        main_text = convert_markup(main_text, variant)
        if main_slot.content_model == ContentModel.MARKDOWN:
            content = render_markdown_text(main_text, image_map=images)
        else:
            content = render_wikitext(
                main_text, image_map=images, interwiki_map=interwiki_render_map()
            )
        content = str(
            apply_filters(
                "render.html",
                content,
                page=page,
                content_model=main_slot.content_model,
            )
        )
        content = convert_html(content, variant)
    watching = is_watching(user=request.user, page=page)
    properties = state[SlotRole.PROPERTIES].as_json()
    page_category_rows = _visible_category_rows(properties)
    is_hidden_category = (
        page.namespace == CATEGORY and HIDDEN_CATEGORY_MAGIC_WORD in main_slot.text.casefold()
    )
    subcategory_rows: list[dict[str, str]] = []
    category_rows: list[dict[str, str]] = []
    if page.namespace == CATEGORY and page.primary_title:
        normalized_page_title = normalize_title(page.primary_title, CATEGORY)
        subcategory_rows, category_rows = _category_member_rows(
            request.user,
            normalized_page_title,
        )
    summary = plain_text_summary(content)
    return render(
        request,
        "webui/page.html",
        {
            "title": canonical_title,
            "page": page,
            "revision": revision,
            "content": content,
            "media_map": media_map,
            "meta_description": summary,
            "meta_structured_data": article_json_ld(
                title=canonical_title,
                url=request.build_absolute_uri(request.path),
                description=summary,
                modified=revision.created_at.isoformat(),
                author=revision.author_name or None,
                language=variant or get_language() or None,
            ),
            "category_rows": category_rows,
            "subcategory_rows": subcategory_rows,
            "page_category_rows": page_category_rows,
            "is_category_page": page.namespace == CATEGORY,
            "is_hidden_category": is_hidden_category,
            "is_template_page": page.namespace == TEMPLATE,
            "templatedata": templatedata,
            "templatedata_description": templatedata_summary["description"],
            "templatedata_params": templatedata_summary["params"],
            "templatedata_error": templatedata_error,
            "templatedata_url": (
                wiki_templatedata_url(canonical_title) if page.namespace == TEMPLATE else ""
            ),
            "watching": watching,
            "watch_action": "unwatch" if watching else "watch",
            "watch_label": "Unwatch" if watching else "Watch",
            "can_edit": can(request.user, "edit", page),
            "can_move": can(request.user, "move", page),
            "can_delete": can(request.user, "delete", page),
            "can_protect": can(request.user, "protect", page),
            "edit_url": wiki_edit_url(canonical_title),
            "properties_url": wiki_properties_url(canonical_title),
            "move_url": wiki_move_url(canonical_title),
            "delete_url": reverse("wiki-delete", kwargs={"title": canonical_title}),
            "protect_url": reverse("wiki-protect", kwargs={"title": canonical_title}),
        },
    )


def create_view(request) -> HttpResponse:
    """Ask for a title and send the reader to the editor for that page.

    A new page has no title in the URL yet, so a plain link cannot start one.
    This small form fills that gap without adding a second editing surface: it
    normalizes the title, sends existing titles to their page, and everything
    else to ``edit_view``.
    """
    if not (
        can(request.user, "edit")
        or can(
            request.user,
            "edit",
            namespace=USER_TALK,
            title=request.user.get_username() if request.user.is_authenticated else "",
        )
    ):
        return HttpResponseForbidden(ui("You do not have permission to create pages."))

    captcha_required = captcha_enabled() and request.user.is_anonymous
    form = CreatePageForm(request.POST or None, captcha_required=captcha_required)
    if (
        request.method == "POST"
        and form.is_valid()
        and validate_captcha_form(request, form, required=captcha_required)
    ):
        try:
            normalized = normalize_title(form.cleaned_data["title"])
        except InvalidTitle as exc:
            form.add_error("title", getattr(exc, "message", str(exc)))
        else:
            if not can(
                request.user,
                "edit",
                title=normalized.display,
                namespace=normalized.namespace,
                title_key=normalized.key,
            ):
                form.add_error("title", ui("You do not have permission to create pages."))
            elif normalized.namespace == MEDIAWIKI and not can(request.user, "edit_interface"):
                form.add_error(
                    "title",
                    gettext("Editing interface messages needs the interface right."),
                )
            else:
                try:
                    resolution = resolve_title(normalized.full_title)
                except PageNotFound:
                    return HttpResponseRedirect(wiki_edit_url(normalized.full_title))
                except (InvalidTitle, RedirectLoop) as exc:
                    raise Http404 from exc
                canonical = _full_title(
                    resolution.canonical_binding.namespace,
                    resolution.canonical_binding.display_title,
                )
                return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical}))
    return render(
        request,
        "webui/create.html",
        {
            "form": form,
            "captcha_question": captcha_question(request, required=captcha_required),
        },
    )


def edit_view(request, title: str) -> HttpResponse:
    """Render an edit form and persist content and properties through core services."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except PageNotFound:
        return _missing_edit_view(request, title)
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(wiki_edit_url(canonical_title))
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    revision = page.current_revision
    if revision is None:
        raise Http404
    state = get_revision_state(revision)
    content_model = state[SlotRole.MAIN].content_model
    # ConfirmEdit-style gate: anonymous edits need an answer, signed-in edits do not.
    captcha_required = captcha_enabled() and request.user.is_anonymous
    if request.method == "GET":
        form = EditPageForm(
            initial={"main": state[SlotRole.MAIN].text, "base_revid": revision.pk},
            captcha_required=captcha_required,
        )
        return _render_edit_form(
            request,
            canonical_title,
            form,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
        )

    form = EditPageForm(request.POST, captcha_required=captcha_required)
    if not form.is_valid() or not validate_captcha_form(request, form, required=captcha_required):
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=400,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
        )

    try:
        edit_page(
            page_id=page.pk,
            author=request.user,
            base_revid=form.cleaned_data["base_revid"],
            main=form.cleaned_data["main"],
            comment=form.cleaned_data["comment"],
            minor=form.cleaned_data["minor"],
            tags=parse_tag_names(form.cleaned_data.get("tags", "")),
        )
    except EditConflict:
        form.add_error(
            None,
            "This page changed while you were editing. Copy your text, reload, and compare.",
        )
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=409,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
        )
    except (ContentValidationError, InvalidTitle, TitleConflict, UnknownTag, InactiveTag) as exc:
        form.add_error(None, getattr(exc, "message", str(exc)))
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=400,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


@require_POST
def edit_preview_view(request, title: str) -> JsonResponse:
    """Render the submitted editor text without creating a revision.

    The preview uses the same template expansion, image map and render contract
    as the reading path, so what the editor shows is what saving would show.
    It never validates, deduplicates or stores content.
    """
    if not can(request.user, "edit"):
        return JsonResponse(
            {"error": gettext("You do not have permission to edit this page.")},
            status=403,
        )

    page = None
    canonical_title = title
    content_model: str = ContentModel.MARKDOWN
    try:
        resolution = resolve_title(title)
    except PageNotFound:
        pass
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc
    else:
        page = resolution.page
        if not can(request.user, "edit", page):
            return JsonResponse(
                {"error": gettext("You do not have permission to edit this page.")},
                status=403,
            )
        canonical_title = _full_title(
            resolution.canonical_binding.namespace,
            resolution.canonical_binding.display_title,
        )
        revision = page.current_revision
        if revision is not None:
            state = get_revision_state(revision)
            content_model = state[SlotRole.MAIN].content_model

    text = expand_templates(
        request.POST.get("main", ""),
        user=request.user,
        context_title=canonical_title,
    )
    images, media_map = image_render_maps(text)
    variant = variant_for_request(request)
    text = convert_markup(text, variant)
    if content_model == ContentModel.MARKDOWN:
        html = render_markdown_text(text, image_map=images)
    else:
        html = render_wikitext(text, image_map=images, interwiki_map=interwiki_render_map())
    html = str(apply_filters("render.html", html, page=page, content_model=content_model))
    html = convert_html(html, variant)
    return JsonResponse({"html": html, "media": media_map})


def properties_view(request, title: str) -> HttpResponse:
    """Render and save the page's structured properties as an ordinary revision."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(wiki_properties_url(canonical_title))
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    revision = page.current_revision
    if revision is None:
        raise Http404
    state = get_revision_state(revision)
    properties = state[SlotRole.PROPERTIES].as_json()
    is_file_page = page.namespace == FILE

    if request.method == "GET":
        default_sort_key = properties.get("default_sort_key", "")
        form = PropertiesForm(
            initial={
                "base_revid": revision.pk,
                "default_sort_key": default_sort_key if isinstance(default_sort_key, str) else "",
                **_file_property_initial(properties),
            }
        )
        return _render_properties_form(
            request,
            canonical_title,
            form,
            properties=properties,
            file_page=is_file_page,
        )

    form = PropertiesForm(request.POST)
    if not form.is_valid():
        return _render_properties_form(
            request,
            canonical_title,
            form,
            properties=properties,
            file_page=is_file_page,
            posted=request.POST,
            status=400,
        )

    try:
        edit_page(
            page_id=page.pk,
            author=request.user,
            base_revid=form.cleaned_data["base_revid"],
            properties=_properties_from_cleaned(
                properties,
                form.cleaned_data,
                is_file_page=is_file_page,
            ),
            comment=form.cleaned_data["comment"],
            minor=form.cleaned_data["minor"],
        )
    except EditConflict:
        form.add_error(
            None,
            "This page changed while you were editing. Reload and try again.",
        )
        return _render_properties_form(
            request,
            canonical_title,
            form,
            properties=properties,
            file_page=is_file_page,
            posted=request.POST,
            status=409,
        )
    except (ContentValidationError, InvalidTitle, TitleConflict) as exc:
        form.add_error(None, getattr(exc, "message", str(exc)))
        return _render_properties_form(
            request,
            canonical_title,
            form,
            properties=properties,
            file_page=is_file_page,
            posted=request.POST,
            status=400,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


def templatedata_view(request, title: str) -> HttpResponse:
    """Render and save a Template page's TemplateData as an ordinary revision.

    The JSON block is rewritten in place through the page edit service, so the
    mandatory ``base_revid`` check, edit permission, protection and history apply
    like any other edit. Other namespaces are rejected with a 404.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    if page.namespace != TEMPLATE:
        raise Http404
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(wiki_templatedata_url(canonical_title))
    if not can(request.user, "edit", page):
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    revision = page.current_revision
    if revision is None:
        raise Http404
    state = get_revision_state(revision)
    main_text = state[SlotRole.MAIN].text
    try:
        existing = parse_templatedata(main_text)
        parse_error = ""
    except InvalidTemplateData as exc:
        existing = None
        parse_error = exc.message

    if request.method == "GET":
        description = ""
        if isinstance(existing, dict):
            raw_description = existing.get("description")
            if isinstance(raw_description, str):
                description = raw_description
        form = TemplateDataForm(initial={"base_revid": revision.pk, "description": description})
        return _render_templatedata_form(
            request,
            canonical_title,
            form,
            rows=_templatedata_rows(existing),
            parse_error=parse_error,
        )

    form = TemplateDataForm(request.POST)
    if not form.is_valid():
        return _render_templatedata_form(
            request,
            canonical_title,
            form,
            rows=_posted_templatedata_rows(request.POST),
            parse_error=parse_error,
            status=400,
        )

    try:
        set_templatedata(
            page_id=page.pk,
            author=request.user,
            base_revid=form.cleaned_data["base_revid"],
            data=_merge_templatedata(existing, form.cleaned_data),
            comment=form.cleaned_data["comment"],
            minor=form.cleaned_data["minor"],
        )
    except EditConflict:
        form.add_error(
            None,
            "This page changed while you were editing. Reload and try again.",
        )
        return _render_templatedata_form(
            request,
            canonical_title,
            form,
            rows=_posted_templatedata_rows(request.POST),
            parse_error=parse_error,
            status=409,
        )
    except (ContentValidationError, InvalidTitle, TitleConflict) as exc:
        form.add_error(None, getattr(exc, "message", str(exc)))
        return _render_templatedata_form(
            request,
            canonical_title,
            form,
            rows=_posted_templatedata_rows(request.POST),
            parse_error=parse_error,
            status=400,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to edit this page."))

    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


def _blank_templatedata_row() -> dict[str, object]:
    """Return an empty parameter row for the editor."""
    return {
        "name": "",
        "label": "",
        "description": "",
        "type": "unknown",
        "default": "",
        "example": "",
        "aliases": "",
        "required": False,
        "removed": False,
    }


def _templatedata_rows(data: dict | None) -> list[dict[str, object]]:
    """Return editable parameter rows plus two blank add-row placeholders."""
    rows: list[dict[str, object]] = []
    if isinstance(data, dict):
        for param in summarize_templatedata(data)["params"]:
            rows.append(
                {
                    "name": param["name"],
                    "label": param["label"],
                    "description": param["description"],
                    "type": param["type"],
                    "default": param["default"],
                    "example": param["example"],
                    "aliases": ", ".join(param["aliases"]),
                    "required": param["required"],
                    "removed": False,
                }
            )
    rows.extend(_blank_templatedata_row() for _ in range(2))
    return rows


def _posted_templatedata_rows(post) -> list[dict[str, object]]:
    """Return submitted parameter rows, preserving removed and required checkboxes."""
    names = post.getlist("param_name")
    removed = set(post.getlist("remove_param"))
    required = set(post.getlist("param_required"))

    def value(field: str, index: int) -> str:
        """Return one repeated field value at ``index``."""
        values = post.getlist(f"param_{field}")
        return values[index] if index < len(values) else ""

    rows: list[dict[str, object]] = []
    for index, name in enumerate(names):
        rows.append(
            {
                "name": name,
                "label": value("label", index),
                "description": value("description", index),
                "type": value("type", index) or "unknown",
                "default": value("default", index),
                "example": value("example", index),
                "aliases": value("aliases", index),
                "required": str(index) in required,
                "removed": str(index) in removed,
            }
        )
    rows.extend(_blank_templatedata_row() for _ in range(2))
    return rows


def _merge_templatedata(existing: dict | None, cleaned: dict) -> dict:
    """Build a TemplateData object from editor rows, preserving unedited keys.

    ``format``, ``maps``, unknown top-level keys and per-parameter keys the editor
    does not expose (such as ``suggestedvalues``) survive an edit round trip.
    """
    data = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    description = str(cleaned.get("description", "")).strip()
    if description:
        data["description"] = description
    else:
        data.pop("description", None)

    raw_params = data.get("params")
    existing_params = raw_params if isinstance(raw_params, dict) else {}
    params: dict[str, dict] = {}
    names: list[str] = []
    for row in cleaned.get("parameter_rows", []):
        name = str(row["name"])
        previous = existing_params.get(name)
        param = dict(previous) if isinstance(previous, dict) else {}
        for key in ("label", "description", "default", "example"):
            value = str(row.get(key, "")).strip()
            if value:
                param[key] = value
            else:
                param.pop(key, None)
        param_type = str(row.get("type", "unknown"))
        if param_type and param_type != "unknown":
            param["type"] = param_type
        else:
            param.pop("type", None)
        if row.get("required"):
            param["required"] = True
        else:
            param.pop("required", None)
        aliases = row.get("aliases") or []
        if aliases:
            param["aliases"] = list(aliases)
        else:
            param.pop("aliases", None)
        params[name] = param
        names.append(name)
    data["params"] = params
    data["paramOrder"] = names
    return data


def _render_templatedata_form(
    request,
    title: str,
    form: TemplateDataForm,
    *,
    rows: list[dict[str, object]],
    parse_error: str = "",
    status: int = 200,
) -> HttpResponse:
    """Render the TemplateData editor with its parameter rows and type choices."""
    return render(
        request,
        "webui/templatedata.html",
        {
            "title": title,
            "form": form,
            "parameter_rows": rows,
            "param_types": PARAM_TYPES,
            "parse_error": parse_error,
        },
        status=status,
    )


def _file_property_initial(properties: dict) -> dict[str, str]:
    """Return the file-metadata initial values for the property editor."""
    file_info = properties.get("file")
    file_info = file_info if isinstance(file_info, dict) else {}
    return {
        "description": file_info.get("description", ""),
        "license": file_info.get("license", ""),
        "author": file_info.get("author", ""),
        "source": file_info.get("source", ""),
    }


def _properties_from_cleaned(properties: dict, cleaned: dict, *, is_file_page: bool) -> dict:
    """Build a complete properties object from the property editor's rows."""
    updated = copy_properties(properties)
    titles = updated.get("titles")
    if not isinstance(titles, dict):
        titles = {"primary": properties.get("titles", {}).get("primary", ""), "aliases": []}
        updated["titles"] = titles
    titles["aliases"] = cleaned["aliases"]
    updated["categories"] = cleaned["categories"]
    updated["default_sort_key"] = cleaned.get("default_sort_key", "")
    updated["infobox"] = cleaned["infobox"]
    if is_file_page:
        updated = build_file_properties(
            updated,
            description=cleaned["description"],
            license=cleaned["license"],
            author=cleaned["author"],
            source=cleaned["source"],
        )
    return updated


def _text_rows(values: list[str]) -> list[dict]:
    """Return editable text rows plus blank rows for adding new values."""
    rows = [{"value": value, "removed": False} for value in values if isinstance(value, str)]
    rows.extend({"value": "", "removed": False} for _ in range(2))
    return rows


def _infobox_rows(infobox: dict) -> list[dict]:
    """Return key/value rows plus blank rows for adding new entries."""
    rows = [
        {"key": key, "value": value, "removed": False}
        for key, value in infobox.items()
        if isinstance(key, str) and isinstance(value, str)
    ]
    rows.extend({"key": "", "value": "", "removed": False} for _ in range(2))
    return rows


def _posted_text_rows(post, field: str, remove_field: str) -> list[dict]:
    """Return submitted text rows, preserving removed checkboxes for re-rendering."""
    values = post.getlist(field)
    removed = set(post.getlist(remove_field))
    rows = [
        {"value": value, "removed": str(index) in removed} for index, value in enumerate(values)
    ]
    rows.extend({"value": "", "removed": False} for _ in range(2))
    return rows


def _posted_infobox_rows(post) -> list[dict]:
    """Return submitted infobox rows, preserving removed checkboxes."""
    keys = post.getlist("infobox_key")
    values = post.getlist("infobox_value")
    removed = set(post.getlist("remove_infobox"))
    rows = [
        {"key": key, "value": value, "removed": str(index) in removed}
        for index, (key, value) in enumerate(zip(keys, values))
    ]
    rows.extend({"key": "", "value": "", "removed": False} for _ in range(2))
    return rows


def _category_entry_text(entry: object) -> tuple[str, str]:
    """Return ``(title, explicit_sort_key)`` for a property category entry."""
    if isinstance(entry, str):
        return entry, ""
    if isinstance(entry, dict):
        title = entry.get("title")
        sort_key = entry.get("sort_key", "")
        if isinstance(title, str):
            return title, sort_key if isinstance(sort_key, str) else ""
    return "", ""


def _category_text_rows(entries: list[object]) -> list[dict]:
    """Return editable category rows with titles and sort keys."""
    rows = []
    for entry in entries:
        raw, sort_key = _category_entry_text(entry)
        if raw.strip():
            rows.append(
                {
                    "value": _category_display(raw),
                    "sort_key": sort_key,
                    "removed": False,
                }
            )
    rows.extend({"value": "", "sort_key": "", "removed": False} for _ in range(2))
    return rows


def _posted_category_rows(post) -> list[dict]:
    """Return submitted category rows, preserving removed checkboxes."""
    titles = post.getlist("category")
    sort_keys = post.getlist("category_sort_key")
    removed = set(post.getlist("remove_category"))
    rows = [
        {
            "value": value,
            "sort_key": sort_keys[index] if index < len(sort_keys) else "",
            "removed": str(index) in removed,
        }
        for index, value in enumerate(titles)
    ]
    rows.extend({"value": "", "sort_key": "", "removed": False} for _ in range(2))
    return rows


def _property_rows(properties: dict, *, posted=None) -> dict[str, list[dict]]:
    """Return the alias, category and infobox rows for the property editor."""
    titles = properties.get("titles")
    titles = titles if isinstance(titles, dict) else {}
    aliases = titles.get("aliases")
    aliases = aliases if isinstance(aliases, list) else []
    categories = properties.get("categories")
    categories = categories if isinstance(categories, list) else []
    infobox = properties.get("infobox")
    infobox = infobox if isinstance(infobox, dict) else {}
    if posted is not None:
        return {
            "alias_rows": _posted_text_rows(posted, "alias", "remove_alias"),
            "category_rows": _posted_category_rows(posted),
            "infobox_rows": _posted_infobox_rows(posted),
        }
    return {
        "alias_rows": _text_rows([item for item in aliases if isinstance(item, str)]),
        "category_rows": _category_text_rows(categories),
        "infobox_rows": _infobox_rows(infobox),
    }


def _render_properties_form(
    request,
    title: str,
    form: PropertiesForm,
    *,
    properties: dict,
    file_page: bool,
    posted=None,
    status: int = 200,
) -> HttpResponse:
    """Render the property editor with its row lists and current title."""
    context = {
        "title": title,
        "form": form,
        "file_page": file_page,
        **_property_rows(properties, posted=posted),
    }
    return render(request, "webui/properties.html", context, status=status)


def _render_edit_form(
    request,
    title: str,
    form: EditPageForm,
    *,
    status: int = 200,
    page_exists: bool = True,
    captcha_question: str = "",
    content_model: str = ContentModel.MARKDOWN,
) -> HttpResponse:
    """Render the content editor with its canonical title and supplied status."""
    return render(
        request,
        "webui/edit.html",
        {
            "title": title,
            "form": form,
            "page_exists": page_exists,
            "captcha_question": captcha_question,
            "content_model": content_model,
        },
        status=status,
    )


def _full_title(namespace: int, display_title: str) -> str:
    """Return a namespace-prefixed display title for browser URLs and headings."""
    prefix = namespace_name(namespace)
    return f"{prefix}:{display_title}" if prefix else display_title


def _is_text(value: object) -> bool:
    """Return whether a properties list entry is a non-empty string."""
    return isinstance(value, str) and bool(value.strip())


def _category_display(raw: str) -> str:
    """Return a category title's display form, tolerating malformed legacy values."""
    try:
        return normalize_title(raw, CATEGORY).display
    except InvalidTitle:
        return raw


def _category_rows_from_properties(properties: dict) -> list[dict[str, str]]:
    """Return linked category rows for a properties object, deduplicated by key."""
    raw_categories = properties.get("categories")
    if not isinstance(raw_categories, list):
        return []
    rows: dict[str, dict[str, str]] = {}
    for raw in raw_categories:
        if not _is_text(raw):
            continue
        try:
            category = normalize_title(raw, CATEGORY)
        except InvalidTitle:
            continue
        rows.setdefault(
            category.key,
            {
                "title": category.display,
                "normalized": category.key,
                "url": reverse(
                    "wiki-page",
                    kwargs={"title": _full_title(CATEGORY, category.display)},
                ),
            },
        )
    return list(rows.values())


def _visible_category_rows(properties: dict) -> list[dict[str, str]]:
    """Return category links for a page, omitting hidden and tracking categories.

    Server-managed tracking categories live in a separate properties key, so they
    are normally absent here already; the built-in hidden set also covers legacy
    rows that listed one explicitly.
    """
    rows = _category_rows_from_properties(properties)
    hidden = hidden_category_keys(row["normalized"] for row in rows)
    hidden |= system_hidden_category_keys(row["normalized"] for row in rows)
    return [row for row in rows if row["normalized"] not in hidden]


def _category_member_rows(
    user, normalized_title
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return ``(subcategories, pages)`` for one category, titles resolved in a prefetch."""
    subcategories: list[dict[str, str]] = []
    pages: list[dict[str, str]] = []
    bindings = category_members(
        normalized_title.key,
        namespace=CATEGORY,
        hide_suppressed_revisions=not can_review_suppressed(user),
    )
    for binding in bindings:
        title = binding.page.primary_title or f"Page {binding.page_id}"
        row = {
            "page_url": reverse(
                "wiki-page",
                kwargs={"title": _full_title(binding.page.namespace, title)},
            ),
            "title": title,
        }
        if binding.page.namespace == CATEGORY:
            subcategories.append(row)
        else:
            pages.append(row)
    return subcategories, pages


def _file_page_response(
    request,
    page,
    revision,
    state,
    canonical_title: str,
) -> HttpResponse:
    """Render a File-namespace description page with its file facts."""
    from apps.file.models import File

    normalized = normalize_title(canonical_title, FILE)
    file_record = File.objects.filter(
        namespace=FILE,
        title=normalized.display,
        is_deleted=False,
    ).first()

    main_slot = state[SlotRole.MAIN]
    main_text = expand_templates(main_slot.text, user=request.user, context_title=canonical_title)
    images, media_map = image_render_maps(main_text)
    variant = variant_for_request(request)
    main_text = convert_markup(main_text, variant)
    if main_slot.content_model == ContentModel.MARKDOWN:
        content = render_markdown_text(main_text, image_map=images)
    else:
        content = render_wikitext(main_text, image_map=images, interwiki_map=interwiki_render_map())
    content = str(
        apply_filters(
            "render.html",
            content,
            page=page,
            content_model=main_slot.content_model,
        )
    )
    content = convert_html(content, variant)

    properties = state[SlotRole.PROPERTIES].as_json()
    raw_file_info = properties.get("file")
    file_info = raw_file_info if isinstance(raw_file_info, dict) else {}
    category_rows = _visible_category_rows(properties)

    watching = is_watching(user=request.user, page=page)
    return render(
        request,
        "webui/file.html",
        {
            "title": canonical_title,
            "file": file_record,
            "has_page": True,
            "download_url": (
                reverse("api-file-download", kwargs={"file_id": file_record.pk})
                if file_record is not None
                else ""
            ),
            "content": content,
            "media_map": media_map,
            "page": page,
            "revision": revision,
            "can_edit": can(request.user, "edit", page),
            "can_move": can(request.user, "move", page),
            "can_delete": can(request.user, "delete", page),
            "can_protect": can(request.user, "protect", page),
            "edit_url": wiki_edit_url(canonical_title),
            "properties_url": wiki_properties_url(canonical_title),
            "move_url": wiki_move_url(canonical_title),
            "delete_url": reverse("wiki-delete", kwargs={"title": canonical_title}),
            "protect_url": reverse("wiki-protect", kwargs={"title": canonical_title}),
            "watching": watching,
            "watch_action": "unwatch" if watching else "watch",
            "file_info": file_info,
            "category_rows": category_rows,
        },
    )


def _file_view(request, raw_title: str) -> HttpResponse | None:
    """Render a File-namespace description page, or return ``None`` if it is not one."""
    try:
        normalized = normalize_title(raw_title)
    except InvalidTitle:
        return None
    if normalized.namespace != FILE:
        return None
    if not can(request.user, "read"):
        raise Http404

    from apps.file.models import File

    file_record = File.objects.filter(
        namespace=FILE,
        title=normalized.display,
        is_deleted=False,
    ).first()
    if file_record is None:
        return None
    return render(
        request,
        "webui/file.html",
        {
            "title": normalized.full_title,
            "file": file_record,
            "has_page": False,
            "download_url": reverse("api-file-download", kwargs={"file_id": file_record.pk}),
            "can_create": can(request.user, "edit"),
            "create_url": wiki_edit_url(normalized.full_title),
            "file_info": {},
            "category_rows": [],
            "content": "",
        },
    )


def _diff_view(request, page, oldid: str | None, diff_value: str) -> HttpResponse:
    """Render a unified diff for ``diff=prev`` or an explicit revision range."""
    if not oldid:
        raise Http404
    try:
        base_revision = resolve_revision(oldid)
        if diff_value == "prev":
            old_revision = base_revision.parent_revision
            new_revision = base_revision
        else:
            old_revision = base_revision
            new_revision = resolve_revision(diff_value)
    except (InvalidRevisionSlug, RevisionNotFound) as exc:
        raise Http404 from exc
    if old_revision is None:
        raise Http404

    for revision in (old_revision, new_revision):
        if revision.page_id != page.pk:
            raise Http404
        if revision.suppressed and not can_review_suppressed(request.user):
            raise Http404

    result = diff_revisions(old_revision, new_revision)
    main_slot = result["slots"].get(SlotRole.MAIN, {})
    unified = main_slot.get("unified", "")
    # The diff shows source lines; convert their visible text for the reader while
    # leaving link destinations and other protected constructs unchanged.
    unified = convert_markup(unified, variant_for_request(request))
    return render(
        request,
        "webui/diff.html",
        {
            "title": page.primary_title or f"Page {page.pk}",
            "old_revid": old_revision.pk,
            "new_revid": new_revision.pk,
            "unified": unified,
        },
    )


def watch_view(request, title: str) -> HttpResponse:
    """Toggle the caller's watchlist entry for a page.

    The optional ``days`` or ``expiry`` form field sets when the watch stops
    counting; omitting both keeps it indefinitely.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc
    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404
    if not request.user.is_authenticated:
        return HttpResponseForbidden(ui("Sign in to manage your watchlist"))
    if request.POST.get("action") == "unwatch":
        unwatch_page(user=request.user, page=page)
    else:
        try:
            expires_at = expiry_from_request(request)
        except ValueError as exc:
            return HttpResponseBadRequest(str(exc))
        watch_page(user=request.user, page=page, expires_at=expires_at)
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


def move_view(request, title: str) -> HttpResponse:
    """Render a rename form and move the page through the core service."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(wiki_move_url(canonical_title))
    if not can(request.user, "move", page):
        return HttpResponseForbidden(ui("You do not have permission to move this page."))
    if page.current_revision_id is None:
        raise Http404

    if request.method == "GET":
        form = MovePageForm(
            initial={
                "new_title": resolution.canonical_binding.display_title,
                "reason": "",
                "create_redirect": True,
            }
        )
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form},
        )

    form = MovePageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form},
            status=400,
        )
    try:
        result = move_page(
            page_id=page.pk,
            new_title=form.cleaned_data["new_title"],
            author=request.user,
            base_revid=page.current_revision_id,
            reason=form.cleaned_data["reason"],
            create_redirect=form.cleaned_data["create_redirect"],
        ).value
    except EditConflict:
        form.add_error(
            None,
            "This page changed while you were moving it. Reload and try again.",
        )
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form},
            status=409,
        )
    except (ContentValidationError, InvalidTitle, TitleConflict) as exc:
        form.add_error(None, getattr(exc, "message", str(exc)))
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form},
            status=400,
        )
    except PageNotFound as exc:
        raise Http404 from exc
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to move this page."))

    new_title = _full_title(result.page.namespace, result.new_primary)
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": new_title}))


def delete_view(request, title: str) -> HttpResponse:
    """Render a deletion confirmation and soft-delete the page through the service."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(
            reverse("wiki-delete", kwargs={"title": canonical_title})
        )
    if not can(request.user, "delete", page):
        return HttpResponseForbidden(ui("You do not have permission to delete this page."))
    revision = page.current_revision
    if revision is None:
        raise Http404

    if request.method == "GET":
        form = DeletePageForm(initial={"base_revid": revision.pk})
        return render(
            request,
            "webui/delete.html",
            {"title": canonical_title, "form": form},
        )

    form = DeletePageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/delete.html",
            {"title": canonical_title, "form": form},
            status=400,
        )
    try:
        delete_page(
            page_id=page.pk,
            author=request.user,
            base_revid=form.cleaned_data["base_revid"],
            reason=form.cleaned_data["reason"],
        )
    except EditConflict:
        form.add_error(
            None,
            gettext("This page changed while you were deleting it. Reload and try again."),
        )
        return render(
            request,
            "webui/delete.html",
            {"title": canonical_title, "form": form},
            status=409,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to delete this page."))
    except DomainError as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/delete.html",
            {"title": canonical_title, "form": form},
            status=exc.http_status,
        )

    messages.success(request, ui("Deleted %(title)s.", title=canonical_title))
    return HttpResponseRedirect(reverse("wiki-home"))


def undelete_view(request, title: str) -> HttpResponse:
    """Resolve a soft-deleted title through binding history and restore it."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        normalized = normalize_title(title)
        binding = find_deleted_page(normalized.full_title)
    except InvalidTitle as exc:
        raise Http404 from exc
    if binding is None or not binding.page.is_deleted:
        raise Http404

    page = binding.page
    if not can(request.user, "restore", page):
        return HttpResponseForbidden(ui("You do not have permission to restore this page."))
    revision = page.current_revision
    if revision is None:
        raise Http404
    deleted_title = _full_title(binding.namespace, binding.display_title)

    if request.method == "GET":
        form = UndeletePageForm(initial={"base_revid": revision.pk})
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form},
        )

    form = UndeletePageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form},
            status=400,
        )
    try:
        restored = restore_page(
            page_id=page.pk,
            author=request.user,
            base_revid=form.cleaned_data["base_revid"],
            reason=form.cleaned_data["reason"],
        ).value
    except EditConflict:
        form.add_error(
            None,
            gettext("This page changed while you were restoring it. Reload and try again."),
        )
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form},
            status=409,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to restore this page."))
    except DomainError as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form},
            status=exc.http_status,
        )

    restored_title = (
        _full_title(restored.namespace, restored.primary_title)
        if restored.primary_title
        else deleted_title
    )
    messages.success(request, ui("Restored %(title)s.", title=restored_title))
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": restored_title}))


def protect_view(request, title: str) -> HttpResponse:
    """Render and apply structured edit/move/create protection for a page."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
        return HttpResponsePermanentRedirect(
            reverse("wiki-protect", kwargs={"title": canonical_title})
        )
    if not can(request.user, "protect", page):
        return HttpResponseForbidden(ui("You do not have permission to protect this page."))
    revision = page.current_revision
    if revision is None:
        raise Http404

    actions = ("edit", "move", "create")
    if request.method == "GET":
        active = [row for row in page.protections.all() if row.is_active]
        initial: dict[str, object] = {"base_revid": revision.pk}
        for action in actions:
            row = next((row for row in active if row.action == action), None)
            initial[f"{action}_level"] = row.level if row is not None else "open"
        expiries = {
            row.expires_at for row in active if row.action in actions and row.expires_at is not None
        }
        if len(expiries) == 1:
            initial["expires"] = expiries.pop()
        form = ProtectPageForm(initial=initial)
        return render(
            request,
            "webui/protect.html",
            {"title": canonical_title, "form": form},
        )

    form = ProtectPageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/protect.html",
            {"title": canonical_title, "form": form},
            status=400,
        )
    try:
        protect_page(
            page_id=page.pk,
            author=request.user,
            protection={action: form.cleaned_data[f"{action}_level"] for action in actions},
            base_revid=form.cleaned_data["base_revid"],
            reason=form.cleaned_data["reason"],
            expires_at=form.cleaned_data["expires"],
        )
    except EditConflict:
        form.add_error(
            None,
            gettext("This page changed while you were protecting it. Reload and try again."),
        )
        return render(
            request,
            "webui/protect.html",
            {"title": canonical_title, "form": form},
            status=409,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to protect this page."))
    except DomainError as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/protect.html",
            {"title": canonical_title, "form": form},
            status=exc.http_status,
        )

    messages.success(request, ui("Protection updated for %(title)s.", title=canonical_title))
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


def _restorable_deleted_binding(user, raw_title: str):
    """Return a deleted title binding only when ``user`` may restore it.

    The read path uses this to offer an undelete link without revealing deleted
    titles to callers who lack the deletion right.
    """
    if not can(user, "restore"):
        return None
    try:
        binding = find_deleted_page(raw_title)
    except InvalidTitle:
        return None
    if binding is None or not can(user, "restore", binding.page):
        return None
    return binding


def _missing_edit_view(request, title: str) -> HttpResponse:
    """Create a page from the browser when the title does not exist yet."""
    try:
        normalized = normalize_title(title)
    except InvalidTitle as exc:
        raise Http404 from exc
    if not can(
        request.user,
        "edit",
        title=normalized.display,
        namespace=normalized.namespace,
        title_key=normalized.key,
    ):
        return HttpResponseForbidden(ui("You do not have permission to create pages."))
    if normalized.namespace == MEDIAWIKI and not can(request.user, "edit_interface"):
        return HttpResponseForbidden(ui("You do not have permission to edit the interface."))

    captcha_required = captcha_enabled() and request.user.is_anonymous
    if request.method == "GET":
        form = EditPageForm(
            initial={"main": "", "base_revid": 0},
            captcha_required=captcha_required,
        )
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
        )

    form = EditPageForm(request.POST, captcha_required=captcha_required)
    if not form.is_valid() or not validate_captcha_form(request, form, required=captcha_required):
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            status=400,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
        )
    try:
        create_page(
            title=normalized.display,
            namespace=normalized.namespace,
            main_content=form.cleaned_data["main"],
            author=request.user,
            comment=form.cleaned_data["comment"],
            content_model=ContentModel.MARKDOWN,
            tags=parse_tag_names(form.cleaned_data.get("tags", "")),
        )
    except (ContentValidationError, InvalidTitle, TitleConflict, UnknownTag, InactiveTag) as exc:
        form.add_error(None, exc.message if hasattr(exc, "message") else str(exc))
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            status=400,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to create pages."))
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": normalized.full_title}))


def upload_view(request) -> HttpResponse:
    """Render an upload form and store the submitted file."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    if not request.user.is_authenticated or not can(request.user, "upload"):
        return HttpResponseForbidden(ui("You do not have permission to upload files."))

    if request.method == "GET":
        return render(
            request,
            "webui/upload.html",
            {
                "form": UploadFileForm(),
                "max_bytes": settings.MAX_FILE_UPLOAD_BYTES,
                "category_rows": _text_rows([]),
            },
        )

    form = UploadFileForm(request.POST, request.FILES)
    if not form.is_valid():
        return render(
            request,
            "webui/upload.html",
            {
                "form": form,
                "max_bytes": settings.MAX_FILE_UPLOAD_BYTES,
                "category_rows": _posted_text_rows(request.POST, "category", "remove_category"),
            },
            status=400,
        )
    categories = [value.strip() for value in request.POST.getlist("category") if value.strip()]
    try:
        file_record = upload_file(
            uploaded_file=form.cleaned_data["file"],
            author=request.user,
            title=form.cleaned_data["title"] or None,
            comment=form.cleaned_data["comment"],
            description=form.cleaned_data["description"],
            license=form.cleaned_data["license"],
            author_text=form.cleaned_data["author"],
            source=form.cleaned_data["source"],
            categories=categories,
            tags=parse_tag_names(form.cleaned_data.get("tags", "")),
        ).value
    except (
        FileConflict,
        ContentValidationError,
        InvalidTitle,
        TitleConflict,
        UnknownTag,
        InactiveTag,
    ) as exc:
        form.add_error(None, exc.message if hasattr(exc, "message") else str(exc))
        return render(
            request,
            "webui/upload.html",
            {
                "form": form,
                "max_bytes": settings.MAX_FILE_UPLOAD_BYTES,
                "category_rows": _posted_text_rows(request.POST, "category", "remove_category"),
            },
            status=400,
        )
    except PermissionDenied:
        return HttpResponseForbidden(ui("You do not have permission to create a description page."))
    return HttpResponseRedirect(
        reverse(
            "wiki-page",
            kwargs={"title": _full_title(FILE, file_record.title)},
        )
    )
