"""Superuser-only CheckUser lookup page (ADR 0063)."""

from __future__ import annotations

import ipaddress

from django.conf import settings
from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import render
from django.utils.translation import gettext

from apps.checkuser.services import LookupResult, lookup_ip, lookup_ua, lookup_user, set_hidden
from apps.special.services.operations import record_operation
from apps.user.models import WikiUser

USERNAME_MAX_LENGTH = 150
"""Mirrors ``WikiUser.username`` so the form input stays bounded."""

IP_MAX_LENGTH = 64
"""Enough for an IPv6 address with a zone identifier."""

USER_AGENT_MAX_LENGTH = 512
"""Mirrors the CheckUserEvent user-agent field."""


def special_checkuser_view(request: HttpRequest) -> HttpResponse:
    """Render CheckUser user/IP/user-agent lookups, results and the retention note.

    Only superusers may use the tool. A recognized, non-empty lookup is recorded
    as ``checkuser.lookup`` with the actor, mode and event count. Only a resolved
    account contributes a target ID and title; never persist free-form input in
    the operation log.
    """
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden(gettext("You may not use CheckUser."))

    if request.method == "POST":
        # Hide/unhide one event (issue #27). The flag only affects lookup
        # visibility for non-superusers; the row itself is never edited.
        action = (request.POST.get("action") or "").strip()
        raw_id = (request.POST.get("event_id") or "").strip()
        if action in {"hide", "unhide"} and raw_id.isdigit():
            changed = set_hidden(int(raw_id), hidden=action == "hide")
            if changed:
                record_operation(
                    event=(
                        "checkuser.event_hidden" if action == "hide" else "checkuser.event_unhidden"
                    ),
                    target_type="checkuser",
                    target_id=int(raw_id),
                    actor=request.user,
                    target_title="",
                    details={"event_id": int(raw_id)},
                )
                messages.success(
                    request,
                    gettext("Event hidden.") if action == "hide" else gettext("Event unhidden."),
                )
            else:
                messages.error(request, gettext("That event does not exist."))
        else:
            messages.error(request, gettext("Unknown action."))
        return HttpResponseRedirect(request.get_full_path())

    mode = (request.GET.get("mode") or "").strip()
    user_query = (request.GET.get("user") or "").strip()[:USERNAME_MAX_LENGTH]
    ip_query = (request.GET.get("ip") or "").strip()[:IP_MAX_LENGTH]
    ua_query = (request.GET.get("ua") or "").strip()[:USER_AGENT_MAX_LENGTH]

    result: LookupResult | None = None
    error = ""
    target: WikiUser | None = None
    lookup_error: str | None = None

    if mode == "user" and user_query:
        target = WikiUser.objects.filter(username__iexact=user_query).first()
        if target is None:
            error = gettext("No account has that username.")
        else:
            result = lookup_user(target, viewer=request.user)
    elif mode == "ip" and ip_query:
        try:
            parsed_ip = ipaddress.ip_address(ip_query)
        except ValueError:
            error = gettext("Enter a valid IP address.")
            lookup_error = "invalid_ip"
        else:
            result = lookup_ip(str(parsed_ip), viewer=request.user)
    elif mode == "ua" and ua_query:
        result = lookup_ua(ua_query, viewer=request.user)

    query = user_query if mode == "user" else ip_query if mode == "ip" else ua_query
    if mode in {"user", "ip", "ua"} and query:
        details: dict[str, object] = {
            "mode": mode,
            "events": result.total_events if result is not None else 0,
        }
        if lookup_error:
            details["error"] = lookup_error
        record_operation(
            event="checkuser.lookup",
            target_type="checkuser",
            target_id=target.pk if target is not None else None,
            actor=request.user,
            target_title=target.username if target is not None else "",
            details=details,
        )

    return render(
        request,
        "webui/special/checkuser.html",
        {
            "mode": mode,
            "user_query": user_query,
            "ip_query": ip_query,
            "ua_query": ua_query,
            "result": result,
            "error": error,
            "target": target,
            "retention_days": int(getattr(settings, "DJANKI_CHECKUSER_RETENTION_DAYS", 90)),
        },
    )
