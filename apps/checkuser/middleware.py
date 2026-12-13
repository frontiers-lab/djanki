"""Middleware that binds CheckUser request attribution for the request lifetime."""

from __future__ import annotations

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse

from apps.checkuser.context import (
    activate_request_context,
    build_request_context,
    reset_request_context,
)


class CheckUserContextMiddleware:
    """Expose the client IP, user agent and request id to the event recorder."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Store the next middleware or view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Bind the request attribution, then always restore the previous value."""
        token = activate_request_context(build_request_context(request))
        try:
            return self.get_response(request)
        finally:
            reset_request_context(token)
