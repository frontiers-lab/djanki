"""Per-request metadata used by the CheckUser event recorder.

The recorder runs on the operation hook, which has no ``HttpRequest``. A small
middleware captures the client IP, user agent and request id into a
:class:`~contextvars.ContextVar` so every event written during one request shares
the same attribution without threading the request through every service.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass
from uuid import uuid4

from django.http import HttpRequest

from apps.user.network import client_ip

USER_AGENT_MAX_LENGTH = 512
"""Mirrors the model field so a hostile header cannot grow the row."""
REQUEST_ID_MAX_LENGTH = 64
"""Maximum length of a trusted forwarded request id."""


@dataclass(frozen=True)
class RequestContext:
    """Immutable request attribution captured before the view runs."""

    ip_address: str | None
    user_agent: str
    request_id: str


_CURRENT_REQUEST: ContextVar[RequestContext | None] = ContextVar(
    "checkuser_request_context",
    default=None,
)


def current_request_context() -> RequestContext | None:
    """Return the attribution captured for the active request, if any."""
    return _CURRENT_REQUEST.get()


def build_request_context(request: HttpRequest) -> RequestContext:
    """Capture the client IP, user agent and request id for one request.

    ``X-Request-Id`` is honoured only when it is short and contains just safe
    characters; otherwise a fresh identifier is generated. ``client_ip`` already
    ignores forwarded headers unless the peer is a configured trusted proxy.
    """
    return RequestContext(
        ip_address=client_ip(request),
        user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:USER_AGENT_MAX_LENGTH],
        request_id=_request_id(request),
    )


def _request_id(request: HttpRequest) -> str:
    """Return a sanitized forwarded request id or a new random identifier."""
    supplied = (request.META.get("HTTP_X_REQUEST_ID") or "").strip()
    if (
        0 < len(supplied) <= REQUEST_ID_MAX_LENGTH
        and supplied.isascii()
        and all(character.isalnum() or character in "-_." for character in supplied)
    ):
        return supplied
    return uuid4().hex


def activate_request_context(context: RequestContext) -> Token[RequestContext | None]:
    """Bind *context* to the current task and return the reset token."""
    return _CURRENT_REQUEST.set(context)


def reset_request_context(token: Token[RequestContext | None]) -> None:
    """Restore the previous request context."""
    _CURRENT_REQUEST.reset(token)
