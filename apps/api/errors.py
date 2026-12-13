"""DRF exception handler using the project's error envelope.

REST requests keep ``{"error": {"code", "message", "details"}}``. Requests routed
to the MediaWiki compatibility endpoint (``/api.php``) use MediaWiki's
``{"error": {"code", "info", "details"?}}`` envelope and its HTTP-200 convention
for API-level 4xx failures.
"""

from django.utils.translation import gettext
from rest_framework.response import Response
from rest_framework.views import exception_handler

from apps.api.mediawiki.errors import (
    MediaWikiError,
    mediawiki_error_from_domain,
    mediawiki_error_from_drf,
)
from apps.core.exceptions import DomainError, RateLimited


def _is_mediawiki_request(request) -> bool:
    """Return whether the request targets the MediaWiki compatibility endpoint."""
    if request is None:
        return False
    resolver_match = getattr(request, "resolver_match", None)
    if resolver_match is not None:
        return resolver_match.view_name == "mediawiki-api"
    return getattr(request, "path", "") == "/api.php"


def _mediawiki_http_status(status: int) -> int:
    """Return HTTP 200 for API-level 4xx failures, otherwise ``status``."""
    return 200 if 400 <= status < 500 else status


def _apply_rate_limit_header(response, exc) -> Response:
    """Attach ``Retry-After`` seconds to a rate-limited response."""
    if isinstance(exc, RateLimited):
        retry_after = exc.details.get("retry_after")
        if retry_after is not None:
            response["Retry-After"] = str(retry_after)
    return response


def api_exception_handler(exc, context):
    """Translate domain and DRF errors into ``{"error": ...}`` responses."""
    request = context.get("request") if context else None
    mediawiki = _is_mediawiki_request(request)

    if mediawiki and isinstance(exc, MediaWikiError):
        return Response({"error": exc.as_dict()}, status=exc.http_status)

    if isinstance(exc, DomainError):
        error = exc.as_dict()
        error["message"] = gettext(str(error["message"]))
        if mediawiki:
            domain_response = Response(
                mediawiki_error_from_domain(exc, error["message"]),
                status=_mediawiki_http_status(exc.http_status),
            )
        else:
            domain_response = Response({"error": error}, status=exc.http_status)
        return _apply_rate_limit_header(domain_response, exc)

    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(response.data, dict) and "detail" in response.data:
        code = getattr(exc, "default_code", "error")
        message = gettext(str(response.data["detail"]))
        details = {}
    else:
        code = "validation_error"
        message = gettext("Validation failed")
        details = response.data

    if mediawiki:
        return Response(
            mediawiki_error_from_drf(code, message, details),
            status=_mediawiki_http_status(response.status_code),
        )

    response.data = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
        }
    }
    return response
