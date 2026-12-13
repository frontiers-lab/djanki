"""Superuser-only CheckUser lookup page (ADR 0063)."""

from __future__ import annotations

import ipaddress

from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import render
from django.utils.translation import gettext

from apps.checkuser.services import LookupResult, lookup_ip, lookup_ua, lookup_user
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
    in the public operation log as ``checkuser.lookup`` with the mode, subject and
    event count, so every investigation is accountable. Invalid IP addresses are
    reported without running a query; missing accounts are reported the same way.
    """
    if not request.user.is_authenticated or not request.user.is_superuser:
        return HttpResponseForbidden(gettext("You may not use CheckUser."))

    mode = (request.GET.get("mode") or "").strip()
    user_query = (request.GET.get("user") or "").strip()[:USERNAME_MAX_LENGTH]
    ip_query = (request.GET.get("ip") or "").strip()[:IP_MAX_LENGTH]
    ua_query = (request.GET.get("ua") or "").strip()[:USER_AGENT_MAX_LENGTH]

    result: LookupResult | None = None
    error = ""
    target: WikiUser | None = None
    lookup_error: str | None = None

    if mode == "user" and user_query:
        target = WikiUser.objects.filter(username__iexact=user_query, is_deleted=False).first()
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
            target_title=query[:255],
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
            "retention_days": int(getattr(settings, "DJANKI_CHECKUSER_RETENTION_DAYS", 90)),
        },
    )
