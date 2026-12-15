"""Browser-facing page rendering, editing and canonical redirects."""

import copy
import json
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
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

from apps.abuse.context import collect_abuse_warnings
from apps.core.constants import (
    CODE_CONTENT_MODELS,
    MAIN_CONTENT_MODELS,
    ContentModel,
    SlotRole,
)
from apps.core.exceptions import (
    ContentValidationError,
    DomainError,
    EditConflict,
    InactiveTag,
    InvalidRevisionSlug,
    InvalidTitle,
    PageNotFound,
    PermissionDenied,
    RateLimited,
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
from apps.core.permissions import can, can_review_suppressed, can_view_deleted
from apps.core.selectors import find_deleted_page
from apps.core.services.content import copy_properties
from apps.core.services.diff import diff_revisions
from apps.core.services.links import existing_render_titles
from apps.core.services.moves import move_page
from apps.core.services.interwiki import interwiki_render_map
from apps.core.services.pages import create_page, delete_page, edit_page, restore_page
from apps.core.services.parser import render_code_text, render_markdown_text, render_wikitext
from apps.core.services.protection import protect_page
from apps.core.services.revisions import get_revision_state, resolve_revision
from apps.core.services.tags import parse_tag_names
from apps.core.services.titles import resolve_title
from apps.core.titles import normalize_title
from apps.file.exceptions import FileConflict
from apps.file.models import File
from apps.file.models.usage import FileUsageBinding
from apps.file.services.description import build_file_properties, description_properties
from apps.file.services.media import is_raster_image
from apps.file.services.files import (
    delete_file,
    file_revision_history,
    move_file,
    playback_kind,
    render_file_maps,
    restore_file,
    upload_file,
)
from apps.property.constants import system_hidden_category_keys
from apps.property.selectors import (
    HIDDEN_CATEGORY_MAGIC_WORD,
    category_members,
    hidden_category_keys,
)
from apps.user.network import client_ip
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
from apps.webui.errors import page_not_found, permission_denied
from apps.webui.forms import (
    CreatePageForm,
    DeletePageForm,
    EditPageForm,
    MovePageForm,
    PropertiesForm,
    PROTECTION_FORM_ACTIONS,
    ProtectPageForm,
    TemplateDataForm,
    UndeletePageForm,
    UploadFileForm,
    content_model_choices,
)
from apps.webui.slot_diffs import slot_diff_rows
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


def _redirect_source(request, resolution):
    """Return ``(page, title, is_source)`` honouring ``?redirect=no``.

    With ``redirect=no`` on a redirect title, the source page itself is the
    subject (MediaWiki semantics) instead of its target; the returned title
    is the requested primary title. Otherwise the resolved target and its
    canonical title are returned.
    """
    if resolution.is_redirect and (request.GET.get("redirect") or "").lower() == "no":
        source = resolution.binding.page
        return source, _full_title(source.namespace, resolution.binding.display_title), True
    return (
        resolution.page,
        _full_title(
            resolution.canonical_binding.namespace,
            resolution.canonical_binding.display_title,
        ),
        False,
    )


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

    page, source_title, is_redirect_source = _redirect_source(request, resolution)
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

    if resolution.is_alias or (resolution.is_redirect and not is_redirect_source):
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
    canonical_title = source_title
    if page.namespace == FILE:
        return _file_page_response(request, page, revision, state, canonical_title)

    main_slot = state[SlotRole.MAIN]
    media_map: dict[str, dict[str, str]] = {}
    variant = variant_for_request(request)
    templatedata = None
    templatedata_error = ""
    render_source = main_slot.text
    if page.namespace == TEMPLATE and main_slot.content_model not in CODE_CONTENT_MODELS:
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
        else {"description": "", "format": "", "maps": {}, "params": []}
    )
    if main_slot.content_model in CODE_CONTENT_MODELS:
        # CSS, JavaScript and JSON are data, not prose: escape them verbatim and
        # never expand templates, parse wikitext or run the HTML render filter.
        content = render_code_text(main_slot.text, main_slot.content_model)
    elif page.namespace == MODULE:
        # Module pages hold Lua source: never transclude, convert or render it.
        content = f"<pre><code>{escape(main_slot.text)}</code></pre>"
    else:
        main_text = expand_templates(
            render_source,
            user=request.user,
            context_title=canonical_title,
        )
        file_maps = render_file_maps(main_text)
        media_map = file_maps.viewer
        # Convert visible source (including -{...}- rules) before rendering, then
        # convert the rendered text nodes so plugin output is covered too. Link
        # targets and attributes are protected by both passes.
        main_text = convert_markup(main_text, variant)
        if main_slot.content_model == ContentModel.MARKDOWN:
            content = render_markdown_text(
                main_text,
                image_map=file_maps.images,
                interwiki_map=interwiki_render_map(),
                existing_titles=existing_render_titles(main_text),
                thumbnail_map=file_maps.thumbnails,
                media_map=file_maps.media,
            )
        else:
            content = render_wikitext(
                main_text,
                image_map=file_maps.images,
                thumbnail_map=file_maps.thumbnails,
                media_map=file_maps.media,
                interwiki_map=interwiki_render_map(),
                existing_titles=existing_render_titles(main_text),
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
    category_file_rows: list[dict[str, str]] = []
    category_page_obj = None
    if page.namespace == CATEGORY and page.primary_title:
        normalized_page_title = normalize_title(page.primary_title, CATEGORY)
        subcategory_rows, category_rows, category_file_rows = _category_member_rows(
            request.user,
            normalized_page_title,
        )
        from django.core.paginator import Paginator

        category_page_obj = Paginator(category_rows, 50).get_page(request.GET.get("category_page"))
        category_rows = list(category_page_obj)
    summary = "" if main_slot.content_model in CODE_CONTENT_MODELS else plain_text_summary(content)
    from apps.file.services.page_images import representative_image

    page_image = representative_image(page, request.user)
    og_image_url = request.build_absolute_uri(page_image.url) if page_image else ""
    return render(
        request,
        "webui/page.html",
        {
            "title": canonical_title,
            "page": page,
            "revision": revision,
            "content": content,
            "content_model": main_slot.content_model,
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
            "infobox_rows": _infobox_rows(
                properties.get("infobox") if isinstance(properties.get("infobox"), dict) else {}
            ),
            "category_file_rows": category_file_rows,
            "category_page_obj": category_page_obj,
            "subcategory_rows": subcategory_rows,
            "page_category_rows": page_category_rows,
            "is_category_page": page.namespace == CATEGORY,
            "is_hidden_category": is_hidden_category,
            "is_template_page": page.namespace == TEMPLATE,
            "templatedata": templatedata,
            "templatedata_description": templatedata_summary["description"],
            "templatedata_params": templatedata_summary["params"],
            "templatedata_format": templatedata_summary.get("format", ""),
            "templatedata_maps": (
                json.dumps(templatedata_summary.get("maps") or {}, ensure_ascii=False, indent=2)
                if templatedata_summary.get("maps")
                else ""
            ),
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
            "can_suppress": can(request.user, "suppress", page),
            "og_image_url": og_image_url,
            "is_redirect_source": is_redirect_source,
            "redirect_target_title": (
                _full_title(
                    resolution.canonical_binding.namespace,
                    resolution.canonical_binding.display_title,
                )
                if is_redirect_source
                else ""
            ),
            "slots_url": reverse("wiki-slots", kwargs={"title": canonical_title}),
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
        return permission_denied(request, "edit")

    captcha_required = captcha_enabled() and request.user.is_anonymous
    allow_code_models = can(request.user, "edit_content_model")
    form = CreatePageForm(
        request.POST or None,
        captcha_required=captcha_required,
        allow_code_models=allow_code_models,
    )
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
                    edit_url = wiki_edit_url(normalized.full_title)
                    selected_model = form.cleaned_data.get("content_model", "")
                    if selected_model and selected_model != str(ContentModel.MARKDOWN):
                        edit_url = f"{edit_url}?{urlencode({'model': selected_model})}"
                    return HttpResponseRedirect(edit_url)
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

    page, canonical_title, is_redirect_source = _redirect_source(request, resolution)
    if request.method == "GET" and (
        resolution.is_alias or (resolution.is_redirect and not is_redirect_source)
    ):
        return HttpResponsePermanentRedirect(wiki_edit_url(canonical_title))
    if not can(request.user, "edit", page):
        return permission_denied(request, "edit", page, target_title=canonical_title)

    revision = page.current_revision
    if revision is None:
        raise Http404
    state = get_revision_state(revision)
    content_model = state[SlotRole.MAIN].content_model
    # ConfirmEdit-style gate: anonymous edits need an answer, signed-in edits do not.
    captcha_required = captcha_enabled() and request.user.is_anonymous
    if request.method == "GET":
        form = EditPageForm(
            initial={
                "main": state[SlotRole.MAIN].text,
                "base_revid": revision.pk,
                "content_model": content_model,
            },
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

    posted_model = (request.POST.get("content_model") or "").strip()
    if posted_model and posted_model != content_model:
        form.add_error(
            None,
            gettext(
                "The content model of an existing page cannot be changed; "
                "create a new page with the desired model instead."
            ),
        )
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=400,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
        )

    try:
        with collect_abuse_warnings() as warnings:
            edit_page(
                page_id=page.pk,
                author=request.user,
                base_revid=form.cleaned_data["base_revid"],
                main=form.cleaned_data["main"],
                content_model=posted_model or None,
                comment=form.cleaned_data["comment"],
                minor=form.cleaned_data["minor"],
                tags=parse_tag_names(form.cleaned_data.get("tags", "")),
                request_ip=client_ip(request),
            )
        for warning in warnings:
            messages.warning(request, warning)
    except EditConflict:
        form.add_error(
            None,
            "This page changed while you were editing. Merge your text with the "
            "current version below, then save again.",
        )
        page.refresh_from_db()
        current_revision = page.current_revision
        current_text = ""
        if current_revision is not None:
            current_text = get_revision_state(current_revision)[SlotRole.MAIN].text
        your_text = form.cleaned_data.get("main", "")
        import difflib

        conflict = {
            "current_text": current_text,
            "your_text": your_text,
            "current_revid": page.current_revision_id,
            "diff": "\n".join(
                difflib.unified_diff(
                    current_text.splitlines(),
                    your_text.splitlines(),
                    fromfile="current",
                    tofile="yours",
                    lineterm="",
                )
            ),
        }
        # Rebase the form so a merged save targets the newest revision.
        rebased = request.POST.copy()
        rebased["base_revid"] = str(page.current_revision_id or "")
        form.data = rebased
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=409,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=content_model,
            conflict=conflict,
        )
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return _render_edit_form(
            request,
            canonical_title,
            form,
            status=429,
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
        return permission_denied(request, "edit", page, target_title=canonical_title)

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
    posted_model = request.POST.get("content_model") or ContentModel.MARKDOWN
    content_model: str = (
        posted_model if posted_model in MAIN_CONTENT_MODELS else ContentModel.MARKDOWN
    )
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

    if content_model in CODE_CONTENT_MODELS:
        # Code previews are escaped source, never rendered as wikitext.
        return JsonResponse(
            {
                "html": render_code_text(request.POST.get("main", ""), content_model),
                "media": {},
            }
        )

    text = expand_templates(
        request.POST.get("main", ""),
        user=request.user,
        context_title=canonical_title,
    )
    file_maps = render_file_maps(text)
    variant = variant_for_request(request)
    text = convert_markup(text, variant)
    if content_model == ContentModel.MARKDOWN:
        html = render_markdown_text(
            text,
            image_map=file_maps.images,
            interwiki_map=interwiki_render_map(),
            existing_titles=existing_render_titles(text),
            thumbnail_map=file_maps.thumbnails,
            media_map=file_maps.media,
        )
    else:
        html = render_wikitext(
            text,
            image_map=file_maps.images,
            thumbnail_map=file_maps.thumbnails,
            media_map=file_maps.media,
            interwiki_map=interwiki_render_map(),
            existing_titles=existing_render_titles(text),
        )
    html = str(apply_filters("render.html", html, page=page, content_model=content_model))
    html = convert_html(html, variant)
    return JsonResponse({"html": html, "media": file_maps.viewer})


def properties_view(request, title: str) -> HttpResponse:
    """Render and save the page's structured properties as an ordinary revision."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except PageNotFound:
        return page_not_found(request, action="edit", title=title)
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc

    page, canonical_title, is_redirect_source = _redirect_source(request, resolution)
    if request.method == "GET" and (
        resolution.is_alias or (resolution.is_redirect and not is_redirect_source)
    ):
        return HttpResponsePermanentRedirect(wiki_properties_url(canonical_title))
    if not can(request.user, "edit", page):
        return permission_denied(request, "edit", page, target_title=canonical_title)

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
            request_ip=client_ip(request),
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
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return _render_properties_form(
            request,
            canonical_title,
            form,
            properties=properties,
            file_page=is_file_page,
            posted=request.POST,
            status=429,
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
        return permission_denied(request, "edit", page, target_title=canonical_title)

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
    except PageNotFound:
        return page_not_found(request, action="edit", title=title)
    except (InvalidTitle, RedirectLoop) as exc:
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
        return permission_denied(request, "edit", page, target_title=canonical_title)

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
        fmt = ""
        maps_text = ""
        if isinstance(existing, dict):
            raw_description = existing.get("description")
            if isinstance(raw_description, str):
                description = raw_description
            raw_format = existing.get("format")
            if isinstance(raw_format, str):
                fmt = raw_format
            raw_maps = existing.get("maps")
            if isinstance(raw_maps, dict) and raw_maps:
                maps_text = json.dumps(raw_maps, ensure_ascii=False, indent=2)
        form = TemplateDataForm(
            initial={
                "base_revid": revision.pk,
                "description": description,
                "format": fmt,
                "maps": maps_text,
            }
        )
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
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return _render_templatedata_form(
            request,
            canonical_title,
            form,
            rows=_posted_templatedata_rows(request.POST),
            parse_error=parse_error,
            status=429,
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
        return permission_denied(request, "edit", page, target_title=canonical_title)

    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": canonical_title}))


def _blank_templatedata_row() -> dict[str, object]:
    """Return an empty parameter row for the editor."""
    return {
        "name": "",
        "label": "",
        "description": "",
        "type": "unknown",
        "default": "",
        "default_type": "string",
        "example": "",
        "aliases": "",
        "suggestedvalues": "",
        "required": False,
        "removed": False,
    }


def _templatedata_rows(data: dict | None) -> list[dict[str, object]]:
    """Return editable parameter rows plus two blank add-row placeholders."""
    rows: list[dict[str, object]] = []
    if isinstance(data, dict):
        for param in summarize_templatedata(data)["params"]:
            default = param["default"]
            if isinstance(default, bool):
                default_type, default_text = "boolean", "true" if default else "false"
            elif isinstance(default, (int, float)):
                default_type, default_text = "number", json.dumps(default)
            elif isinstance(default, str):
                default_type, default_text = "string", default
            else:
                default_type, default_text = "string", ""
            suggested = param["suggestedvalues"]
            suggested_text = (
                json.dumps(suggested, ensure_ascii=False, indent=2)
                if any(isinstance(item, dict) for item in suggested)
                else "\n".join(str(item) for item in suggested)
            )
            rows.append(
                {
                    "name": param["name"],
                    "label": param["label"],
                    "description": param["description"],
                    "type": param["type"],
                    "default": default_text,
                    "default_type": default_type,
                    "example": param["example"],
                    "aliases": ", ".join(param["aliases"]),
                    "suggestedvalues": suggested_text,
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
                "default_type": value("default_type", index) or "string",
                "example": value("example", index),
                "aliases": value("aliases", index),
                "suggestedvalues": value("suggestedvalues", index),
                "required": str(index) in required,
                "removed": str(index) in removed,
            }
        )
    rows.extend(_blank_templatedata_row() for _ in range(2))
    return rows


def _merge_templatedata(existing: dict | None, cleaned: dict) -> dict:
    """Build a TemplateData object from editor rows, preserving unedited keys.

    ``format``, ``maps`` and ``suggestedvalues`` are edited explicitly; unknown
    top-level and per-parameter keys survive an edit round trip. A parameter's
    ``default`` keeps the JSON type chosen in the editor.
    """
    data = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    description = str(cleaned.get("description", "")).strip()
    if description:
        data["description"] = description
    else:
        data.pop("description", None)
    fmt = str(cleaned.get("format") or "").strip()
    if fmt:
        data["format"] = fmt
    else:
        data.pop("format", None)
    maps = cleaned.get("maps_value")
    if isinstance(maps, dict) and maps:
        data["maps"] = maps
    else:
        data.pop("maps", None)

    raw_params = data.get("params")
    existing_params = raw_params if isinstance(raw_params, dict) else {}
    params: dict[str, dict] = {}
    names: list[str] = []
    for row in cleaned.get("parameter_rows", []):
        name = str(row["name"])
        previous = existing_params.get(name)
        param = dict(previous) if isinstance(previous, dict) else {}
        for key in ("label", "description", "example"):
            value = str(row.get(key, "")).strip()
            if value:
                param[key] = value
            else:
                param.pop(key, None)
        default_value = row.get("default_value")
        if default_value is None and str(row.get("default", "")).strip():
            default_value = str(row["default"]).strip()
        if default_value is None:
            param.pop("default", None)
        else:
            param["default"] = default_value
        suggested = row.get("suggestedvalues") or []
        if suggested:
            param["suggestedvalues"] = list(suggested)
        else:
            param.pop("suggestedvalues", None)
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
        key: value if isinstance(value, str) else ""
        for key in ("description", "license", "author", "source")
        for value in [file_info.get(key, "")]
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
    # The editor only round-trips string infobox values. Non-string values
    # (numbers, booleans, lists, objects written through the API) are shown
    # read-only and must survive a save instead of being silently dropped;
    # a cleaned string row with the same key replaces one explicitly.
    existing_infobox = properties.get("infobox")
    preserved = (
        {
            key: copy.deepcopy(value)
            for key, value in existing_infobox.items()
            if isinstance(key, str) and not isinstance(value, str)
        }
        if isinstance(existing_infobox, dict)
        else {}
    )
    preserved.update(cleaned["infobox"])
    updated["infobox"] = preserved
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


def _preserved_infobox_rows(infobox: dict) -> list[dict]:
    """Return read-only rows for non-string infobox values the editor preserves."""
    return [
        {"key": key, "value": json.dumps(value, ensure_ascii=False, sort_keys=True)}
        for key, value in infobox.items()
        if isinstance(key, str) and not isinstance(value, str)
    ]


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
    infobox = properties.get("infobox")
    context = {
        "title": title,
        "form": form,
        "file_page": file_page,
        "preserved_infobox_rows": _preserved_infobox_rows(
            infobox if isinstance(infobox, dict) else {}
        ),
        **_property_rows(properties, posted=posted),
    }
    return render(request, "webui/properties.html", context, status=status)


def _tag_input_context(request) -> dict:
    """Return change-tag input visibility and the active tag names."""
    from apps.core.models.tag import ChangeTag

    allowed = can(request.user, "apply_change_tags")
    return {
        "can_apply_tags": allowed,
        "available_tags": (
            list(
                ChangeTag.objects.filter(active=True)
                .order_by("name")
                .values_list("name", flat=True)[:200]
            )
            if allowed
            else []
        ),
    }


def _render_edit_form(
    request,
    title: str,
    form: EditPageForm,
    *,
    status: int = 200,
    page_exists: bool = True,
    captcha_question: str = "",
    content_model: str = ContentModel.MARKDOWN,
    conflict: dict | None = None,
) -> HttpResponse:
    """Render the content editor with its canonical title and supplied status."""
    allow_code_models = can(request.user, "edit_content_model")
    try:
        content_model_label = str(ContentModel(content_model).label)
    except ValueError:
        content_model_label = content_model
    return render(
        request,
        "webui/edit.html",
        {
            "title": title,
            "form": form,
            "page_exists": page_exists,
            "captcha_question": captcha_question,
            "content_model": content_model,
            "content_model_label": content_model_label,
            "is_code_model": content_model in CODE_CONTENT_MODELS,
            "content_model_choices": content_model_choices(allow_code_models),
            "allow_code_models": allow_code_models,
            **_tag_input_context(request),
            "conflict": conflict,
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
    for entry in raw_categories:
        # Entries are plain strings or {title, sort_key} objects; a sort key
        # must not make the category vanish from the page footer.
        raw, _sort_key = _category_entry_text(entry)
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
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """Return ``(subcategories, pages, files)`` for one category."""
    subcategories: list[dict[str, str]] = []
    pages: list[dict[str, str]] = []
    files: list[dict[str, str]] = []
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
        elif binding.page.namespace == FILE:
            files.append(row)
        else:
            pages.append(row)
    return subcategories, pages, files


FILE_VERSION_LIMIT = 50
"""Most upload versions rendered on a file page; the API paginates the rest."""


def _file_record_for_title(title: str, *, deleted: bool) -> File | None:
    """Return the live or deleted ``File`` row at a File-namespace title."""
    try:
        normalized = normalize_title(title, FILE)
    except InvalidTitle:
        return None
    if normalized.namespace != FILE:
        return None
    return (
        File.objects.select_related("current_revision")
        .filter(namespace=FILE, title=normalized.display, is_deleted=deleted)
        .first()
    )


def _file_revision_rows(file_record: File, page_number: int = 1) -> tuple[list[dict], bool]:
    """Return bounded upload-version rows and whether more exist.

    Each row pairs the immutable revision with its download URL and marks the
    file's current version so the template can render the history without extra
    queries or per-row service calls.
    """
    offset = max(0, page_number - 1) * FILE_VERSION_LIMIT
    revisions = list(file_revision_history(file_record)[offset : offset + FILE_VERSION_LIMIT + 1])
    has_more = len(revisions) > FILE_VERSION_LIMIT
    rows = [
        {
            "revision": revision,
            "download_url": reverse(
                "api-file-revision-download",
                kwargs={"file_id": file_record.pk, "revision_id": revision.pk},
            ),
            "is_current": revision.pk == file_record.current_revision_id,
        }
        for revision in revisions[:FILE_VERSION_LIMIT]
    ]
    return rows, has_more


def _file_extra_context(request, file_record: File | None) -> dict:
    """Return preview, EXIF, usage and version-pagination context for a file."""
    if file_record is None:
        return {
            "preview_url": "",
            "exif_rows": [],
            "usage_rows": [],
            "versions_page": 1,
            "versions_has_prev": False,
        }
    try:
        versions_page = max(1, int(request.GET.get("versions") or "1"))
    except ValueError:
        versions_page = 1
    exif_rows: list[dict[str, str]] = []
    if file_record.exif:
        try:
            parsed = json.loads(file_record.exif)
        except (TypeError, ValueError):
            parsed = {}
        if isinstance(parsed, dict):
            exif_rows = [
                {"key": str(key), "value": str(value)} for key, value in sorted(parsed.items())
            ]
    usage_rows = []
    try:
        key = normalize_title(file_record.title, FILE).key
    except InvalidTitle:
        key = ""
    if key:
        bindings = (
            FileUsageBinding.objects.filter(
                namespace=FILE, normalized_title=key, released_at__isnull=True
            )
            .select_related("page")
            .order_by("page_id")[:100]
        )
        for binding in bindings:
            page = binding.page
            if page.is_deleted or not can(request.user, "read", page):
                continue
            title = page.primary_title or f"Page {page.pk}"
            usage_rows.append(
                {
                    "title": _full_title(page.namespace, title),
                    "url": reverse(
                        "wiki-page", kwargs={"title": _full_title(page.namespace, title)}
                    ),
                }
            )
    return {
        "preview_url": (
            reverse("api-file-inline", kwargs={"file_id": file_record.pk})
            if is_raster_image(file_record.mime_type) and not file_record.is_deleted
            else ""
        ),
        "exif_rows": exif_rows,
        "usage_rows": usage_rows,
        "versions_page": versions_page,
        "versions_has_prev": versions_page > 1,
    }


def _file_version_upload_url(title: str) -> str:
    """Return the upload form URL that preloads a file title and its base revision."""
    return f"{reverse('wiki-upload')}?{urlencode({'title': title})}"


def _file_page_response(
    request,
    page,
    revision,
    state,
    canonical_title: str,
) -> HttpResponse:
    """Render a File-namespace description page with its file facts and versions."""
    normalized = normalize_title(canonical_title, FILE)
    file_record = _file_record_for_title(normalized.full_title, deleted=False)

    main_slot = state[SlotRole.MAIN]
    viewer_map: dict[str, dict[str, str]] = {}
    if main_slot.content_model in CODE_CONTENT_MODELS:
        content = render_code_text(main_slot.text, main_slot.content_model)
    else:
        main_text = expand_templates(
            main_slot.text, user=request.user, context_title=canonical_title
        )
        file_maps = render_file_maps(main_text)
        viewer_map = file_maps.viewer
        variant = variant_for_request(request)
        main_text = convert_markup(main_text, variant)
        if main_slot.content_model == ContentModel.MARKDOWN:
            content = render_markdown_text(
                main_text,
                image_map=file_maps.images,
                interwiki_map=interwiki_render_map(),
                existing_titles=existing_render_titles(main_text),
                thumbnail_map=file_maps.thumbnails,
                media_map=file_maps.media,
            )
        else:
            content = render_wikitext(
                main_text,
                image_map=file_maps.images,
                thumbnail_map=file_maps.thumbnails,
                media_map=file_maps.media,
                interwiki_map=interwiki_render_map(),
                existing_titles=existing_render_titles(main_text),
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

    properties = state[SlotRole.PROPERTIES].as_json()
    raw_file_info = properties.get("file")
    file_info = raw_file_info if isinstance(raw_file_info, dict) else {}
    category_rows = _visible_category_rows(properties)
    revision_rows: list[dict] = []
    has_more_revisions = False
    if file_record is not None:
        revision_rows, has_more_revisions = _file_revision_rows(
            file_record, _file_extra_context(request, file_record)["versions_page"]
        )
    player_type = playback_kind(file_record)
    media_url = (
        reverse("api-file-inline", kwargs={"file_id": file_record.pk})
        if player_type and file_record is not None
        else ""
    )

    watching = is_watching(user=request.user, page=page)
    return render(
        request,
        "webui/file.html",
        {
            "title": canonical_title,
            "file": file_record,
            "has_page": True,
            "file_deleted": False,
            "download_url": (
                reverse("api-file-download", kwargs={"file_id": file_record.pk})
                if file_record is not None
                else ""
            ),
            "content": content,
            "media_map": viewer_map,
            "playback_type": player_type,
            "media_url": media_url,
            "page": page,
            "revision": revision,
            "can_edit": can(request.user, "edit", page),
            "can_move": can(request.user, "move", page) and can(request.user, "move_file", page),
            "can_delete": can(request.user, "delete", page),
            "can_protect": can(request.user, "protect", page),
            "can_upload": file_record is not None and can(request.user, "upload"),
            "version_upload_url": _file_version_upload_url(canonical_title),
            "revision_rows": revision_rows,
            "has_more_revisions": has_more_revisions,
            **_file_extra_context(request, file_record),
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
    """Render a File-namespace view for a live or privileged deleted file.

    A live file without a description page keeps the facts view. Once the file is
    soft-deleted, ordinary readers get ``None`` (and therefore the normal 404),
    while callers who may review deleted content see the retained versions and a
    restore link.
    """
    try:
        normalized = normalize_title(raw_title)
    except InvalidTitle:
        return None
    if normalized.namespace != FILE:
        return None
    if not can(request.user, "read"):
        raise Http404

    file_record = _file_record_for_title(normalized.full_title, deleted=False)
    if file_record is not None:
        revision_rows, has_more_revisions = _file_revision_rows(
            file_record, _file_extra_context(request, file_record)["versions_page"]
        )
        player_type = playback_kind(file_record)
        return render(
            request,
            "webui/file.html",
            {
                "title": normalized.full_title,
                "file": file_record,
                "has_page": False,
                "file_deleted": False,
                "download_url": reverse("api-file-download", kwargs={"file_id": file_record.pk}),
                "playback_type": player_type,
                "media_url": (
                    reverse("api-file-inline", kwargs={"file_id": file_record.pk})
                    if player_type
                    else ""
                ),
                "can_create": can(request.user, "edit"),
                "can_move": can(request.user, "move"),
                "can_delete": can(request.user, "delete"),
                "move_url": wiki_move_url(normalized.full_title),
                "delete_url": reverse("wiki-delete", kwargs={"title": normalized.full_title}),
                "can_upload": can(request.user, "upload"),
                "version_upload_url": _file_version_upload_url(normalized.full_title),
                "create_url": wiki_edit_url(normalized.full_title),
                "revision_rows": revision_rows,
                "has_more_revisions": has_more_revisions,
                **_file_extra_context(request, file_record),
                "file_info": {},
                "category_rows": [],
                "content": "",
            },
        )

    deleted_record = _file_record_for_title(normalized.full_title, deleted=True)
    if deleted_record is None or not can_view_deleted(request.user):
        return None
    revision_rows, has_more_revisions = _file_revision_rows(
        deleted_record, _file_extra_context(request, deleted_record)["versions_page"]
    )
    return render(
        request,
        "webui/file.html",
        {
            "title": normalized.full_title,
            "file": deleted_record,
            "has_page": False,
            "file_deleted": True,
            "download_url": "",
            "playback_type": "",
            "media_url": "",
            "can_restore": can(request.user, "restore"),
            "restore_url": reverse("wiki-undelete", kwargs={"title": normalized.full_title}),
            "can_create": False,
            "can_upload": False,
            "version_upload_url": "",
            "revision_rows": revision_rows,
            "has_more_revisions": has_more_revisions,
            **_file_extra_context(request, deleted_record),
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
    return render(
        request,
        "webui/diff.html",
        {
            "title": page.primary_title or f"Page {page.pk}",
            "old_revid": old_revision.pk,
            "new_revid": new_revision.pk,
            "slot_diffs": slot_diff_rows(result, variant_for_request(request)),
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
    except PageNotFound:
        return page_not_found(request, action="read", title=title)
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc
    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404
    if not request.user.is_authenticated:
        return permission_denied(
            request,
            "edit",
            page,
            target_title=title,
            message=ui("Sign in to manage your watchlist"),
        )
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
    """Render a rename form and move a page or file through the shared services.

    A File-namespace page is moved with :func:`apps.file.services.files.move_file`
    so the ``File`` row and its description page rename together and the old title
    keeps a redirect. Every other namespace keeps ordinary page-move semantics.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    page = None
    file_record = None
    try:
        resolution = resolve_title(title)
    except PageNotFound:
        # A legacy file without a description page can still be moved.
        try:
            normalized = normalize_title(title)
        except InvalidTitle as exc:
            raise Http404 from exc
        if normalized.namespace != FILE:
            return page_not_found(request, action="move", title=title)
        file_record = _file_record_for_title(normalized.full_title, deleted=False)
        if file_record is None:
            return page_not_found(request, action="move", title=title)
        canonical_title = normalized.full_title
        if not can(request.user, "move") or not can(request.user, "move_file"):
            return permission_denied(request, "move_file", target_title=canonical_title)
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc
    else:
        page = resolution.page
        canonical_title = _full_title(
            resolution.canonical_binding.namespace,
            resolution.canonical_binding.display_title,
        )
        if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
            return HttpResponsePermanentRedirect(wiki_move_url(canonical_title))
        move_action = "move_file" if page.namespace == FILE else "move"
        if not can(request.user, "move", page) or not can(request.user, move_action, page):
            return permission_denied(request, move_action, page, target_title=canonical_title)
        if page.current_revision_id is None:
            raise Http404
        if page.namespace == FILE:
            file_record = _file_record_for_title(canonical_title, deleted=False)
            if file_record is None:
                raise Http404

    is_file = file_record is not None

    if request.method == "GET":
        form = MovePageForm(
            initial={
                "new_title": canonical_title.split(":", 1)[-1],
                "reason": "",
                "create_redirect": True,
            }
        )
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form, "is_file": is_file},
        )

    form = MovePageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form, "is_file": is_file},
            status=400,
        )
    try:
        if file_record is not None:
            moved = move_file(
                file_id=file_record.pk,
                new_title=form.cleaned_data["new_title"],
                author=request.user,
                reason=form.cleaned_data["reason"],
                request_ip=client_ip(request),
            ).value
            new_title = _full_title(FILE, moved.title)
        else:
            assert page is not None
            assert page.current_revision_id is not None
            result = move_page(
                page_id=page.pk,
                new_title=form.cleaned_data["new_title"],
                author=request.user,
                base_revid=page.current_revision_id,
                reason=form.cleaned_data["reason"],
                create_redirect=form.cleaned_data["create_redirect"],
                conflict_policy=form.cleaned_data.get("conflict_policy") or "fail",
                request_ip=client_ip(request),
            ).value
            new_title = _full_title(result.page.namespace, result.new_primary)
    except (FileConflict, EditConflict):
        form.add_error(
            None,
            "This item changed while you were moving it. Reload and try again.",
        )
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form, "is_file": is_file},
            status=409,
        )
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form, "is_file": is_file},
            status=429,
        )
    except (ContentValidationError, InvalidTitle, TitleConflict) as exc:
        form.add_error(None, getattr(exc, "message", str(exc)))
        return render(
            request,
            "webui/move.html",
            {"title": canonical_title, "form": form, "is_file": is_file},
            status=400,
        )
    except PageNotFound:
        return page_not_found(request, action="move", title=canonical_title)
    except PermissionDenied:
        return permission_denied(request, "move", page, target_title=canonical_title)

    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": new_title}))


def delete_view(request, title: str) -> HttpResponse:
    """Render a deletion confirmation and soft-delete a page or file.

    Deleting a File-namespace page removes the ``File`` row's active state and its
    description page together through :func:`delete_file`; a legacy file without a
    description page is reachable here even though title resolution finds no page.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    page = None
    file_record = None
    try:
        resolution = resolve_title(title)
    except PageNotFound:
        try:
            normalized = normalize_title(title)
        except InvalidTitle as exc:
            raise Http404 from exc
        if normalized.namespace != FILE:
            return page_not_found(request, action="delete", title=title)
        file_record = _file_record_for_title(normalized.full_title, deleted=False)
        if file_record is None:
            return page_not_found(request, action="delete", title=title)
        canonical_title = normalized.full_title
    except (InvalidTitle, RedirectLoop) as exc:
        raise Http404 from exc
    else:
        page = resolution.page
        canonical_title = _full_title(
            resolution.canonical_binding.namespace,
            resolution.canonical_binding.display_title,
        )
        if request.method == "GET" and (resolution.is_alias or resolution.is_redirect):
            return HttpResponsePermanentRedirect(
                reverse("wiki-delete", kwargs={"title": canonical_title})
            )
        if page.namespace == FILE:
            file_record = _file_record_for_title(canonical_title, deleted=False)

    if file_record is not None:
        if not can(request.user, "delete", page):
            return permission_denied(
                request,
                "delete",
                page,
                target_title=canonical_title,
            )
        base_revid = page.current_revision_id if page is not None else 0
        if base_revid is None:
            base_revid = 0
    else:
        if page is None:
            return page_not_found(request, action="delete", title=title)
        if not can(request.user, "delete", page):
            return permission_denied(request, "delete", page, target_title=canonical_title)
        base_revid = page.current_revision_id
        if base_revid is None:
            raise Http404

    if request.method == "GET":
        form = DeletePageForm(initial={"base_revid": base_revid})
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
        if file_record is not None:
            delete_file(
                file_id=file_record.pk,
                performer=request.user,
                reason=form.cleaned_data["reason"],
                base_revid=form.cleaned_data["base_revid"],
            )
        else:
            assert page is not None
            delete_page(
                page_id=page.pk,
                author=request.user,
                base_revid=form.cleaned_data["base_revid"],
                reason=form.cleaned_data["reason"],
            )
    except (EditConflict, FileConflict):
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
        return permission_denied(request, "delete", page, target_title=canonical_title)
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


def _deleted_preview(page, file_record) -> dict:
    """Return a bounded preview of deleted content for the restore page."""
    preview: dict[str, object] = {"text": "", "author": "", "saved_at": None, "revisions": 0}
    if page is not None and page.current_revision_id:
        revision = page.current_revision
        if revision is not None and not revision.suppressed:
            try:
                preview["text"] = get_revision_state(revision)[SlotRole.MAIN].text[:4000]
            except Exception:  # noqa: BLE001 - preview is best-effort
                preview["text"] = ""
            preview["author"] = revision.author_name or ""
            preview["saved_at"] = revision.created_at
        preview["revisions"] = page.revisions.count()
    elif file_record is not None:
        preview["text"] = (
            f"{file_record.original_name} · {file_record.mime_type} · "
            f"{file_record.revision_count} version(s)"
        )
        preview["revisions"] = file_record.revision_count
    return preview


def undelete_view(request, title: str) -> HttpResponse:
    """Restore a soft-deleted page or file found through binding history.

    A File-namespace title restores both the ``File`` row and its description page
    through :func:`restore_file`; a legacy file that never had a description page
    still restores from its retained metadata.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        normalized = normalize_title(title)
        binding = find_deleted_page(normalized.full_title)
    except InvalidTitle as exc:
        raise Http404 from exc
    file_record = (
        _file_record_for_title(normalized.full_title, deleted=True)
        if normalized.namespace == FILE
        else None
    )
    if binding is None and file_record is None:
        return page_not_found(request, action="restore", title=title)

    page = binding.page if binding is not None else None
    if page is not None and not page.is_deleted:
        return page_not_found(request, action="restore", title=title)

    if page is not None:
        assert binding is not None
        if not can(request.user, "restore", page):
            deleted_title = _full_title(binding.namespace, binding.display_title)
            return permission_denied(request, "restore", page, target_title=deleted_title)
        deleted_title = _full_title(binding.namespace, binding.display_title)
        base_revid = page.current_revision_id
    else:
        if file_record is None or not can(request.user, "restore"):
            return permission_denied(request, "restore", target_title=normalized.full_title)
        deleted_title = normalized.full_title
        base_revid = 0
    if base_revid is None:
        raise Http404

    preview = _deleted_preview(page, file_record)
    if request.method == "GET":
        form = UndeletePageForm(initial={"base_revid": base_revid})
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form, "preview": preview},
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
        if file_record is not None:
            restored_file = restore_file(
                file_id=file_record.pk,
                performer=request.user,
                reason=form.cleaned_data["reason"],
                base_revid=form.cleaned_data["base_revid"],
            ).value
            restored_title = _full_title(FILE, restored_file.title)
        else:
            assert page is not None
            restored = restore_page(
                page_id=page.pk,
                author=request.user,
                base_revid=form.cleaned_data["base_revid"],
                reason=form.cleaned_data["reason"],
            ).value
            restored_title = (
                _full_title(restored.namespace, restored.primary_title)
                if restored.primary_title
                else deleted_title
            )
    except (EditConflict, FileConflict):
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
        return permission_denied(request, "restore", page, target_title=deleted_title)
    except DomainError as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/undelete.html",
            {"title": deleted_title, "form": form},
            status=exc.http_status,
        )

    messages.success(request, ui("Restored %(title)s.", title=restored_title))
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": restored_title}))


def _protection_form_rows(form: ProtectPageForm) -> list[dict[str, object]]:
    """Return bound level/expiry/cascade fields grouped by protection action."""
    labels = {"edit": "Edit", "move": "Move", "delete": "Delete", "create": "Create"}
    return [
        {
            "action": action,
            "label": labels[action],
            "level": form[f"{action}_level"],
            "expires": form[f"{action}_expires"],
            "cascade": form[f"{action}_cascade"],
        }
        for action in PROTECTION_FORM_ACTIONS
    ]


def protect_view(request, title: str) -> HttpResponse:
    """Render and apply structured edit/move/delete/create protection for a page."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    try:
        resolution = resolve_title(title)
    except PageNotFound:
        return page_not_found(request, action="protect", title=title)
    except (InvalidTitle, RedirectLoop) as exc:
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
        return permission_denied(request, "protect", page, target_title=canonical_title)
    revision = page.current_revision
    if revision is None:
        raise Http404

    actions = PROTECTION_FORM_ACTIONS
    if request.method == "GET":
        active = [row for row in page.protections.all() if row.is_active]
        initial: dict[str, object] = {"base_revid": revision.pk, "protection_form_version": "2"}
        for action in actions:
            row = next((row for row in active if row.action == action), None)
            initial[f"{action}_level"] = row.level if row is not None else "open"
            initial[f"{action}_expires"] = row.expires_at if row is not None else None
            initial[f"{action}_cascade"] = bool(row.cascade) if row is not None else False
        form = ProtectPageForm(initial=initial)
        return render(
            request,
            "webui/protect.html",
            {
                "title": canonical_title,
                "form": form,
                "protection_rows": _protection_form_rows(form),
            },
        )

    form = ProtectPageForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "webui/protect.html",
            {
                "title": canonical_title,
                "form": form,
                "protection_rows": _protection_form_rows(form),
            },
            status=400,
        )
    try:
        if form.cleaned_data.get("protection_form_version") == "2":
            protection = {
                action: form.cleaned_data[f"{action}_level"] or "open" for action in actions
            }
            expiries = form.cleaned_data["expiries"]
            cascades = form.cleaned_data["cascades"]
        else:
            # Legacy shape (no delete/cascade/per-action-expiry fields): only
            # touch actions the caller actually posted, preserving the current
            # expiry and cascade flag for each instead of clearing them.
            current = {row.action: row for row in page.protections.all() if row.is_active}
            protection = {}
            expiries = {}
            cascades = {}
            for action in actions:
                if f"{action}_level" not in request.POST:
                    continue
                protection[action] = form.cleaned_data[f"{action}_level"] or "open"
                row = current.get(action)
                if f"{action}_expires" in request.POST or form.cleaned_data.get("expires"):
                    expiries[action] = form.cleaned_data["expiries"][action]
                else:
                    expiries[action] = row.expires_at if row is not None else None
                cascades[action] = (
                    form.cleaned_data["cascades"][action]
                    if f"{action}_cascade" in request.POST
                    else bool(row.cascade) if row is not None else False
                )
        protect_page(
            page_id=page.pk,
            author=request.user,
            protection=protection,
            base_revid=form.cleaned_data["base_revid"],
            reason=form.cleaned_data["reason"],
            expiries=expiries,
            cascades=cascades,
        )
    except EditConflict:
        form.add_error(
            None,
            gettext("This page changed while you were protecting it. Reload and try again."),
        )
        return render(
            request,
            "webui/protect.html",
            {
                "title": canonical_title,
                "form": form,
                "protection_rows": _protection_form_rows(form),
            },
            status=409,
        )
    except PermissionDenied:
        return permission_denied(request, "protect", page, target_title=canonical_title)
    except DomainError as exc:
        form.add_error(None, exc.message)
        return render(
            request,
            "webui/protect.html",
            {
                "title": canonical_title,
                "form": form,
                "protection_rows": _protection_form_rows(form),
            },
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
        return permission_denied(
            request,
            "edit",
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            target_title=normalized.full_title,
        )
    if normalized.namespace == MEDIAWIKI and not can(request.user, "edit_interface"):
        return permission_denied(
            request,
            "edit_interface",
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            target_title=normalized.full_title,
        )

    captcha_required = captcha_enabled() and request.user.is_anonymous
    allowed_models = {
        key for key, _ in content_model_choices(can(request.user, "edit_content_model"))
    }
    if request.method == "GET":
        requested_model = (request.GET.get("model") or "").strip()
        selected_model = (
            requested_model if requested_model in allowed_models else str(ContentModel.MARKDOWN)
        )
        form = EditPageForm(
            initial={"main": "", "base_revid": 0, "content_model": selected_model},
            captcha_required=captcha_required,
        )
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=selected_model,
        )

    form = EditPageForm(request.POST, captcha_required=captcha_required)
    selected_model = (request.POST.get("content_model") or "").strip() or str(ContentModel.MARKDOWN)
    if selected_model not in allowed_models:
        form.add_error(
            None,
            gettext("You cannot create a page with this content model."),
        )
    if (
        not form.is_valid()
        or not validate_captcha_form(request, form, required=captcha_required)
        or selected_model not in allowed_models
    ):
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            status=400,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=selected_model,
        )
    try:
        with collect_abuse_warnings() as warnings:
            create_page(
                title=normalized.display,
                namespace=normalized.namespace,
                main_content=form.cleaned_data["main"],
                author=request.user,
                comment=form.cleaned_data["comment"],
                content_model=selected_model,
                tags=parse_tag_names(form.cleaned_data.get("tags", "")),
                request_ip=client_ip(request),
            )
        for warning in warnings:
            messages.warning(request, warning)
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return _render_edit_form(
            request,
            normalized.full_title,
            form,
            status=429,
            page_exists=False,
            captcha_question=captcha_question(request, required=captcha_required),
            content_model=selected_model,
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
            content_model=selected_model,
        )
    except PermissionDenied:
        return permission_denied(
            request,
            "edit",
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            target_title=normalized.full_title,
        )
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": normalized.full_title}))


def _render_upload_form(
    request,
    form: UploadFileForm,
    *,
    existing_file: File | None = None,
    posted: bool = False,
    status: int = 200,
    category_rows: list[dict] | None = None,
) -> HttpResponse:
    """Render the upload form, preserving category rows and posted file metadata."""
    posted_file = request.FILES.get("file") if posted else None
    if category_rows is None:
        category_rows = (
            _posted_text_rows(request.POST, "category", "remove_category")
            if posted
            else _text_rows([])
        )
    return render(
        request,
        "webui/upload.html",
        {
            "form": form,
            "max_bytes": settings.MAX_FILE_UPLOAD_BYTES,
            "category_rows": category_rows,
            "version_upload": existing_file is not None,
            "existing_file": existing_file,
            "posted_file_name": getattr(posted_file, "name", "") if posted_file is not None else "",
            "posted_file_size": getattr(posted_file, "size", 0) if posted_file is not None else 0,
            **_tag_input_context(request),
        },
        status=status,
    )


def upload_view(request) -> HttpResponse:
    """Render an upload form and store a new file or a new version of one."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    if not request.user.is_authenticated or not can(request.user, "upload"):
        return permission_denied(request, "upload")

    if request.method == "GET":
        title_param = request.GET.get("title", "").strip()
        existing = _file_record_for_title(title_param, deleted=False) if title_param else None
        initial: dict[str, object] = {}
        category_rows = None
        if existing is not None:
            # Preload the description metadata so a version upload edits the
            # current values instead of starting blank (and then either
            # ignoring or blanking them on save).
            properties = description_properties(existing)
            initial = {
                "title": existing.title,
                "base_revision": existing.current_revision_id,
                **_file_property_initial(properties),
            }
            raw_categories = properties.get("categories")
            category_rows = _category_text_rows(
                raw_categories if isinstance(raw_categories, list) else []
            )
        elif title_param:
            initial = {"title": title_param}
        return _render_upload_form(
            request,
            UploadFileForm(initial=initial),
            existing_file=existing,
            category_rows=category_rows,
        )

    form = UploadFileForm(request.POST, request.FILES)
    posted_title = str(form.data.get("title") or "").strip()
    existing = _file_record_for_title(posted_title, deleted=False) if posted_title else None
    if not form.is_valid():
        return _render_upload_form(
            request,
            form,
            existing_file=existing,
            posted=True,
            status=400,
        )
    removed_categories = set(request.POST.getlist("remove_category"))
    sort_keys = request.POST.getlist("category_sort_key")
    categories = []
    for index, value in enumerate(request.POST.getlist("category")):
        title = value.strip()
        if not title or str(index) in removed_categories:
            continue
        sort_key = sort_keys[index].strip() if index < len(sort_keys) else ""
        categories.append({"title": title, "sort_key": sort_key} if sort_key else title)
    try:
        file_record = upload_file(
            uploaded_file=form.cleaned_data["file"],
            author=request.user,
            title=form.cleaned_data["title"] or None,
            base_revision=form.cleaned_data.get("base_revision") or None,
            comment=form.cleaned_data["comment"],
            main=form.cleaned_data.get("body", "") or form.cleaned_data["description"],
            description=form.cleaned_data["description"],
            license=form.cleaned_data["license"],
            author_text=form.cleaned_data["author"],
            source=form.cleaned_data["source"],
            categories=categories,
            replace_metadata=existing is not None,
            tags=parse_tag_names(form.cleaned_data.get("tags", "")),
            request_ip=client_ip(request),
        ).value
    except FileConflict as exc:
        form.add_error(None, exc.message if hasattr(exc, "message") else str(exc))
        return _render_upload_form(
            request,
            form,
            existing_file=existing,
            posted=True,
            status=409,
        )
    except RateLimited as exc:
        form.add_error(None, exc.message)
        return _render_upload_form(
            request,
            form,
            existing_file=existing,
            posted=True,
            status=429,
        )
    except (
        ContentValidationError,
        InvalidTitle,
        TitleConflict,
        UnknownTag,
        InactiveTag,
    ) as exc:
        form.add_error(None, exc.message if hasattr(exc, "message") else str(exc))
        return _render_upload_form(
            request,
            form,
            existing_file=existing,
            posted=True,
            status=400,
        )
    except PermissionDenied:
        file_title = (
            _full_title(FILE, existing.title)
            if existing is not None
            else _full_title(FILE, form.cleaned_data.get("title", ""))
        )
        return permission_denied(
            request,
            "edit",
            title=file_title,
            namespace=FILE,
            target_title=file_title,
            message=ui("You do not have permission to create a description page."),
        )
    return HttpResponseRedirect(
        reverse(
            "wiki-page",
            kwargs={"title": _full_title(FILE, file_record.title)},
        )
    )
