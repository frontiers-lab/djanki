"""Browser-facing change-tag administration at ``Special:Tags``."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse

from apps.core.models.tag import ChangeTag
from apps.core.exceptions import ContentValidationError, PermissionDenied, UnknownTag
from apps.core.permissions import can
from apps.core.selectors import public_tag_usage_count
from apps.core.services.tags import define_change_tag, set_change_tag_active
from apps.interface.services.messages import ui as _
from apps.webui.forms_tags import TagActivationForm, TagDefinitionForm

PAGE_SIZE = 50
"""Rows per page in the tag registry listing."""


def _forbidden(message: str) -> HttpResponse:
    """Return a short permission-denied response."""
    return HttpResponseForbidden(message)


def _active_filter(raw: str) -> str:
    """Normalize the ``active`` query parameter to ``""``, ``"1"`` or ``"0"``."""
    value = (raw or "").strip().lower()
    if value in {"1", "true", "yes", "active"}:
        return "1"
    if value in {"0", "false", "no", "inactive"}:
        return "0"
    return ""


def _tag_queryset(query: str, active: str):
    """Return the annotated registry queryset for the requested filters.

    ``usage_count`` is annotated rather than counted per row, so the listing stays
    at one query regardless of how many tags or applications exist.
    """
    queryset = ChangeTag.objects.annotate(usage_count=public_tag_usage_count())
    text = query.strip()
    if text:
        queryset = queryset.filter(
            Q(name__icontains=text)
            | Q(display_name__icontains=text)
            | Q(description__icontains=text)
        )
    if active == "1":
        queryset = queryset.filter(active=True)
    elif active == "0":
        queryset = queryset.filter(active=False)
    return queryset.order_by("name")


def _render_tags(
    request: HttpRequest,
    *,
    form: TagDefinitionForm | None = None,
    query: str,
    active: str,
) -> HttpResponse:
    """Render the tag listing and, for managers, the definition form."""
    page_obj = Paginator(_tag_queryset(query, active), PAGE_SIZE).get_page(request.GET.get("page"))
    params = {"q": query, "active": active}
    encoded = urlencode({key: value for key, value in params.items() if value})
    return render(
        request,
        "webui/special/tags.html",
        {
            "page_obj": page_obj,
            "tags": page_obj.object_list,
            "query": query,
            "active_filter": active,
            "page_query": f"&{encoded}" if encoded else "",
            "form": form or TagDefinitionForm(),
            "can_manage": can(request.user, "manage_change_tags"),
        },
    )


def tags_view(request: HttpRequest) -> HttpResponse:
    """List change tags and let permitted accounts define or toggle them.

    Listing requires only the read right; ``core.manage_change_tags`` gates both
    the definition form and every POST. The service remains the authority on
    permissions, slug validity and tag existence.
    """
    if not can(request.user, "read"):
        return _forbidden(_("You may not read this wiki."))

    query = (request.GET.get("q") or "").strip()[:255]
    active = _active_filter(request.GET.get("active") or "")
    can_manage = can(request.user, "manage_change_tags")

    if request.method == "POST":
        if not can_manage:
            return _forbidden(_("You may not manage change tags."))
        action = (request.POST.get("action") or "define").strip()

        if action in {"activate", "deactivate"}:
            toggle = TagActivationForm(request.POST)
            if toggle.is_valid():
                try:
                    set_change_tag_active(
                        name=toggle.cleaned_data["name"],
                        active=toggle.cleaned_data["active"],
                        actor=request.user,
                    )
                except UnknownTag:
                    messages.error(request, _("No change tag has that name."))
                except PermissionDenied:
                    return _forbidden(_("You may not manage change tags."))
                else:
                    messages.success(
                        request,
                        (
                            _("The tag was activated.")
                            if action == "activate"
                            else _("The tag was deactivated.")
                        ),
                    )
                    return redirect(reverse("wiki-special-tags"))
            return _render_tags(request, query=query, active=active)

        form = TagDefinitionForm(request.POST)
        if form.is_valid():
            try:
                define_change_tag(
                    name=form.cleaned_data["name"],
                    display_name=form.cleaned_data["display_name"],
                    description=form.cleaned_data["description"],
                    actor=request.user,
                )
            except ContentValidationError as exc:
                form.add_error("name", str(exc))
            except PermissionDenied:
                return _forbidden(_("You may not manage change tags."))
            else:
                messages.success(request, _("The tag was saved."))
                return redirect(reverse("wiki-special-tags"))
        return _render_tags(request, form=form, query=query, active=active)

    return _render_tags(request, query=query, active=active)
