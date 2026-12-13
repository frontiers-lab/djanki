"""MediaWiki Action API error envelopes.

The Action API reports API-level failures (validation, permission, conflicts and
missing objects) with an HTTP 200 response and an ``error`` object carrying
``code``, ``info`` and optional ``details``. The REST ``/api/v1/`` surface keeps
Djanki's own envelope; only requests routed to ``/api.php`` use this module.

The Djanki domain code is preserved as ``error.djanki_code`` so callers that
need the stable internal identifier can still use it.
"""

from __future__ import annotations

from typing import Any

#: Domain error codes mapped to their closest MediaWiki Action API codes.
DOMAIN_CODE_MAP = {
    "permission_denied": "permissiondenied",
    "page_not_found": "missingtitle",
    "revision_not_found": "nosuchrevid",
    "edit_conflict": "editconflict",
    "title_conflict": "articleexists",
    "invalid_title": "invalidtitle",
    "title_blacklisted": "titleblacklist-forbidden",
    "invalid_content": "badvalue",
    "spam_detected": "spamblacklist",
    "unknown_tag": "badvalue",
    "inactive_tag": "badvalue",
    "rollback_error": "rollbackfailed",
    "invalid_block": "badvalue",
    "block_not_found": "badvalue",
    "ip_blocked": "blocked",
    "ratelimited": "ratelimited",
    "redirect_loop": "redirectloop",
    "invalid_revision_slug": "badvalue",
    "paragraph_locked": "editconflict",
    "invalid_merge_proposal_state": "badvalue",
    "merge_proposal_not_found": "nosuchpageid",
    "hook_vetoed": "badvalue",
    "cannot_thank_self": "badvalue",
    "already_thanked": "alreadythanked",
    "anonymous_revision": "badvalue",
    "thanks_target_hidden": "nosuchrevid",
}
"""Djanki domain codes mapped to MediaWiki Action API error codes."""

#: DRF exception default codes mapped to MediaWiki Action API codes.
DRF_CODE_MAP = {
    "invalid": "badvalue",
    "validation_error": "badvalue",
    "not_found": "missingtitle",
    "permission_denied": "permissiondenied",
    "authentication_failed": "notloggedin",
    "not_authenticated": "notloggedin",
    "parse_error": "badvalue",
    "method_not_allowed": "badvalue",
    "throttled": "ratelimited",
}
"""DRF exception codes mapped to MediaWiki Action API error codes."""


class MediaWikiError(Exception):
    """An Action API failure rendered with MediaWiki's envelope and HTTP 200.

    Used for protocol-level failures that have no Djanki domain equivalent, such
    as the ``assert`` family of global-parameter checks.
    """

    def __init__(
        self,
        code: str,
        info: str,
        *,
        details: dict | None = None,
        http_status: int = 200,
    ) -> None:
        self.code = code
        self.info = info
        self.details = details or {}
        self.http_status = http_status
        super().__init__(info)

    def as_dict(self) -> dict[str, Any]:
        """Return the MediaWiki error object."""
        payload: dict[str, Any] = {"code": self.code, "info": self.info}
        if self.details:
            payload["details"] = self.details
        return payload


def _error_object(
    code: str,
    info: str,
    *,
    details: Any = None,
    djanki_code: str | None = None,
) -> dict[str, Any]:
    """Build a MediaWiki ``error`` object, preserving the Djanki code."""
    payload: dict[str, Any] = {"code": code, "info": info}
    if details:
        payload["details"] = details
    if djanki_code and djanki_code != code:
        payload["djanki_code"] = djanki_code
    return payload


def mediawiki_error_from_domain(
    exc: Any,
    info: str,
) -> dict[str, Any]:
    """Translate a :class:`apps.core.exceptions.DomainError` to MediaWiki shape."""
    djanki_code = str(exc.code)
    code = DOMAIN_CODE_MAP.get(djanki_code, djanki_code)
    if djanki_code == "page_not_found" and "pageid" in exc.details:
        code = "nosuchpageid"
    return {"error": _error_object(code, info, details=exc.details, djanki_code=djanki_code)}


def mediawiki_error_from_drf(
    code: str,
    info: str,
    details: Any,
) -> dict[str, Any]:
    """Translate a DRF exception result to MediaWiki shape.

    The caller decides the HTTP status: API-level 4xx failures become HTTP 200
    (matching MediaWiki), while a 5xx status is preserved because it signals a
    server fault rather than a protocol error.
    """
    mediawiki_code = DRF_CODE_MAP.get(code, code)
    payload = _error_object(mediawiki_code, info, details=details, djanki_code=code)
    return {"error": payload}
