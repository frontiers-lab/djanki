"""Browser-facing abuse-filter administration and hit log (ADR 0062)."""

from __future__ import annotations

from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
)
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.core.exceptions import PermissionDenied
from apps.core.permissions import can, can_review_suppressed

from .exceptions import AbuseFilterError
from .forms import AbuseFilterForm
from .models import AbuseFilter, AbuseFilterLog
from .services.filters import (
    create_abuse_filter,
    get_abuse_filter,
    set_abuse_filter_enabled,
    update_abuse_filter,
)

PAGE_SIZE = 50
"""Rows per page in the hit-log view."""


def _positive_int(raw: str | None) -> int | None:
    """Return a positive integer from a query/post value, or ``None``."""
    try:
        value = int((raw or "").strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _forbidden(message: str) -> HttpResponse:
    """Return a short permission-denied response."""
    return HttpResponseForbidden(message)


def _form_initial(definition: AbuseFilter | None) -> dict[str, object]:
    """Return form initial values for an existing definition."""
    if definition is None:
        return {"actions": "log", "enabled": True}
    return {
        "name": definition.name,
        "description": definition.description,
        "rule": definition.rule,
        "actions": definition.actions,
        "warning_message": definition.warning_message,
        "enabled": definition.enabled,
    }


def _render_filters(
    request: HttpRequest,
    *,
    form: AbuseFilterForm | None = None,
    editing: AbuseFilter | None = None,
) -> HttpResponse:
    """Render the definition list and management form."""
    definitions = list(AbuseFilter.objects.order_by("name", "pk"))
    return render(
        request,
        "webui/special/abuse_filter.html",
        {
            "filters": definitions,
            "form": form or AbuseFilterForm(initial=_form_initial(editing)),
            "editing": editing,
            "can_manage": can(request.user, "edit_interface"),
        },
    )


def abuse_filter_view(request: HttpRequest) -> HttpResponse:
    """List, create, edit, enable and disable abuse-filter definitions.

    The definition surface is administrative: every request, including the
    listing, requires ``core.edit_interface``. The service enforces the same
    permission again and validates the rule expression, actions and any
    referenced change tag.
    """
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    if not can(request.user, "read"):
        return _forbidden(_("You may not read this wiki."))
    if not can(request.user, "edit_interface"):
        return _forbidden(_("You may not manage abuse filters."))

    can_manage = True
    editing = None
    if request.method == "GET" and request.GET.get("edit"):
        editing = get_abuse_filter(_positive_int(request.GET.get("edit")) or 0)
        if editing is None:
            raise Http404

    if request.method == "POST":
        if not can_manage:
            return _forbidden(_("You may not manage abuse filters."))
        action = (request.POST.get("action") or "save").strip()
        if action in {"enable", "disable"}:
            filter_id = _positive_int(request.POST.get("filter_id"))
            if filter_id is None:
                raise Http404
            try:
                set_abuse_filter_enabled(
                    filter_id=filter_id,
                    enabled=action == "enable",
                    actor=request.user,
                )
            except AbuseFilterError as exc:
                messages.error(request, exc.message)
            except PermissionDenied:
                return _forbidden(_("You may not manage abuse filters."))
            else:
                messages.success(
                    request,
                    (
                        _("The abuse filter was enabled.")
                        if action == "enable"
                        else _("The abuse filter was disabled.")
                    ),
                )
            return redirect(reverse("wiki-special-abuse-filter"))

        form = AbuseFilterForm(request.POST)
        filter_id = _positive_int(request.POST.get("filter_id"))
        editing = get_abuse_filter(filter_id) if filter_id is not None else None
        if filter_id is not None and editing is None:
            form.add_error(None, _("No abuse filter has that id."))
        elif form.is_valid():
            try:
                if editing is None:
                    create_abuse_filter(
                        name=form.cleaned_data["name"],
                        description=form.cleaned_data["description"],
                        rule=form.cleaned_data["rule"],
                        actions=form.cleaned_data["actions"],
                        warning_message=form.cleaned_data["warning_message"],
                        enabled=form.cleaned_data["enabled"],
                        actor=request.user,
                    )
                else:
                    update_abuse_filter(
                        editing.pk,
                        name=form.cleaned_data["name"],
                        description=form.cleaned_data["description"],
                        rule=form.cleaned_data["rule"],
                        actions=form.cleaned_data["actions"],
                        warning_message=form.cleaned_data["warning_message"],
                        enabled=form.cleaned_data["enabled"],
                        actor=request.user,
                    )
            except AbuseFilterError as exc:
                form.add_error(None, exc.message)
            except PermissionDenied:
                return _forbidden(_("You may not manage abuse filters."))
            else:
                messages.success(request, _("The abuse filter was saved."))
                return redirect(reverse("wiki-special-abuse-filter"))
        return _render_filters(request, form=form, editing=editing)

    return _render_filters(request, editing=editing)


def abuse_filter_log_view(request: HttpRequest) -> HttpResponse:
    """Render matched-filter history, hiding suppressed details from readers.

    The log needs only ``core.read``. Hidden rows are visible only to callers with
    ``core.suppress_page`` or superuser status. Optional ``filter`` selects one
    definition and ``hidden=1``/``0`` filters the hidden flag for suppressors.
    """
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET"])
    if not can(request.user, "read"):
        return _forbidden(_("You may not read this wiki."))

    can_view_hidden = can_review_suppressed(request.user)
    queryset = AbuseFilterLog.objects.select_related("filter").order_by("-created_at", "-pk")
    if not can_view_hidden:
        queryset = queryset.filter(hidden=False)
    filter_id = _positive_int(request.GET.get("filter"))
    if filter_id is not None:
        queryset = queryset.filter(filter_id=filter_id)
    hidden = (request.GET.get("hidden") or "").strip()
    if can_view_hidden and hidden in {"0", "1"}:
        queryset = queryset.filter(hidden=hidden == "1")

    page_obj = Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))
    params = {
        key: value
        for key, value in {"filter": filter_id, "hidden": hidden}.items()
        if value not in (None, "")
    }
    encoded = urlencode(params)
    return render(
        request,
        "webui/special/abuse_filter_log.html",
        {
            "page_obj": page_obj,
            "logs": page_obj.object_list,
            "filters": list(AbuseFilter.objects.order_by("name", "pk")),
            "selected_filter": filter_id,
            "hidden_filter": hidden,
            "can_view_hidden": can_view_hidden,
            "page_query": f"&{encoded}" if encoded else "",
        },
    )
