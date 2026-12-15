"""Request middleware for IP-block enforcement."""

from __future__ import annotations

import logging
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib.auth import logout
from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from rest_framework.exceptions import AuthenticationFailed

from apps.core.exceptions import IpBlocked
from apps.user.authentication import OAuth2IntrospectionAuthentication
from apps.user.models import ApiToken, BotCredential
from apps.user.models.block import WRITE_BLOCK_ACTIONS, Block
from apps.user.network import client_ip
from apps.user.services.blocks import maintain_autoblocks
from apps.user.services.rights import sync_expired_grants
from apps.user.services.sessions import enforce_session_lifecycle

logger = logging.getLogger(__name__)

__all__ = [
    "BlockedIpMiddleware",
    "ExpiredGroupGrantMiddleware",
    "DeletedUserMiddleware",
    "SessionSecurityMiddleware",
    "UserTimezoneMiddleware",
    "client_ip",
]


class SessionSecurityMiddleware:
    """Enforce idle/absolute session lifetimes before the view runs."""

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Expire, adopt or touch the session, then continue the request."""
        if getattr(getattr(request, "user", None), "is_authenticated", False):
            enforce_session_lifecycle(request)
        return self.get_response(request)


def _has_valid_bot_credential(token_value: str) -> bool:
    """Return whether ``token_value`` matches an active bot credential."""
    credential_id, separator, secret = token_value.partition(":")
    if not separator or not secret:
        return False
    try:
        parsed_id = uuid.UUID(credential_id)
    except ValueError:
        return False
    credential = (
        BotCredential.objects.select_related("user").filter(credential_id=parsed_id).first()
    )
    if (
        credential is None
        or not credential.is_active
        or not credential.user.is_active
        or credential.user.is_deleted
        or not credential.user.has_perm("user.bot")
    ):
        return False
    return check_password(secret, credential.password_hash)


class ExpiredGroupGrantMiddleware:
    """Drop expired group grants before the view runs.

    Login-time sync alone left a temporary grant (for example a time-boxed
    sysop) effective for the whole session lifetime. Checking on each
    authenticated request makes expiry take effect on the next request after
    the deadline, whichever session age that is.
    """

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Sync expired grants for the signed-in user, then continue."""
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            sync_expired_grants(user)
        return self.get_response(request)


class DeletedUserMiddleware:
    """Discard a session whose account has since been soft-deleted.

    A new login is already rejected by ``WikiUserBackend``; this covers sessions
    created before the account was deleted, which would otherwise keep working
    until they expire.
    """

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Log out and anonymize soft-deleted sessions before any view runs."""
        user = getattr(request, "user", None)
        if (
            user is not None
            and getattr(user, "is_authenticated", False)
            and getattr(user, "is_deleted", False)
        ):
            logout(request)
            request.user = AnonymousUser()
        return self.get_response(request)


class UserTimezoneMiddleware:
    """Activate the timezone stored in the session by the preferences page.

    Reading the session instead of the database keeps the middleware free of a
    per-request query; the session value is written at login and whenever the
    preferences form is saved.
    """

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Activate the stored timezone for the request and restore the default."""
        name = request.session.get("djanki_timezone") if hasattr(request, "session") else None
        if name:
            try:
                timezone.activate(ZoneInfo(name))
            except (ZoneInfoNotFoundError, ValueError):
                timezone.deactivate()
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()


def _applies_to_request(block: Block, safe_method: bool) -> bool:
    """Return whether a block's restrictions cover this method-only request.

    Sitewide blocks always apply. A partial block never restricts reads, and an
    anonymous request has no resolved page, so only action restrictions that imply
    a write are enforceable here; page and namespace restrictions on IP targets are
    enforced by :mod:`apps.core.permissions` for authenticated callers.
    """
    restrictions = list(block.restrictions.all())
    if not restrictions:
        return True
    if safe_method:
        return False
    return any(
        restriction.kind == "action" and restriction.value in WRITE_BLOCK_ACTIONS
        for restriction in restrictions
    )


def _blocks_for_request_user(blocks: list[Block], request: HttpRequest) -> list[Block]:
    """Drop derived autoblocks whose source account is the current caller.

    A derived IP block exists to stop the blocked account from continuing from a
    new address, but the account itself is already denied by its user-targeted
    block. Applying the derived row to that same caller would replace the
    specific block explanation with a generic IP error and could surprise the
    request path; other users sharing the address still see the IP row.
    """
    user = getattr(request, "user", None)
    user_id = getattr(user, "pk", None)
    if user_id is None:
        return blocks
    result: list[Block] = []
    for block in blocks:
        source = block.autoblock_source
        if source is not None and source.target_id == user_id:
            continue
        result.append(block)
    return result


def _prefers_html_block_page(request: HttpRequest) -> bool:
    """Return whether a blocked request should receive the browser error page.

    Machine endpoints under ``/api/`` and ``/internal/`` and callers that ask for
    JSON keep the existing envelope. Everything else is a browser route, where an
    HTML explanation with the block reason and a sign-in link is more useful than
    bare JSON.
    """
    path = request.path or ""
    if path.startswith(("/api/", "/internal/")) or path == "/api.php":
        return False
    accept = request.headers.get("Accept", "")
    if "application/json" in accept and "text/html" not in accept:
        return False
    return True


def _blocked_ip_response(
    request: HttpRequest,
    error: IpBlocked,
    block: Block | None,
) -> HttpResponse:
    """Render a blocked browser request, keeping the JSON envelope elsewhere."""
    if not _prefers_html_block_page(request):
        return JsonResponse({"error": error.as_dict()}, status=error.http_status)

    authenticated = bool(getattr(request.user, "is_authenticated", False))
    context: dict[str, object] = {
        "error_title": gettext("Your network address is blocked"),
        "error_message": gettext(
            "Requests from this address cannot make changes while the block is active."
        ),
        "reason": "blocked",
        "action": "",
        "action_label": "",
        "target_title": "",
        "block_reason": getattr(block, "reason", "") or "",
        "blocked_by_name": getattr(block, "blocked_by_name", "") or "",
        "block_expires_at": getattr(block, "expires_at", None),
        "sign_in_url": "" if authenticated else reverse("wiki-login"),
        "unblock_url": (
            reverse("wiki-user-talk", kwargs={"username": request.user.get_username()})
            if authenticated
            else ""
        ),
        "page_url": "",
        "search_url": "",
        "create_url": "",
    }
    return render(request, "webui/error.html", context, status=error.http_status)


class BlockedIpMiddleware:
    """Enforce hard anonymous IP blocks and soft edit-only IP blocks.

    Session-authenticated requests (``request.user`` is already populated by
    ``AuthenticationMiddleware``) are governed by the user-targeted block checks in
    ``apps.core.permissions``. Valid token, bot and OAuth2 bearer requests also skip
    hard IP blocks; arbitrary authorization headers do not. Soft blocks still reject
    unsafe methods for authenticated and anonymous clients while allowing safe reads.

    When an authenticated caller's address changes, the middleware asks the block
    service to derive any missing subsequent-IP autoblocks. Only active
    user-targeted blocks that explicitly requested autoblock participate.
    """

    def __init__(self, get_response):
        """Store the next middleware/view in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Record authenticated IPs, derive autoblocks and enforce IP block semantics."""
        ip = client_ip(request)
        if ip:
            user = getattr(request, "user", None)
            if user is not None and getattr(user, "is_authenticated", False):
                if user.record_last_used_ip(ip):
                    try:
                        maintain_autoblocks(user, current_ip=ip)
                    except Exception:  # noqa: BLE001 - autoblock is auxiliary
                        logger.exception("Could not derive autoblocks for user %s", user.pk)

            safe_method = request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}
            has_credentials = self._has_credentials(request)
            if not safe_method or not has_credentials:
                blocks = _blocks_for_request_user(
                    Block.active_blocks_for_ip(ip),
                    request,
                )
                soft = [
                    block
                    for block in blocks
                    if block.soft and _applies_to_request(block, safe_method)
                ]
                hard = [
                    block
                    for block in blocks
                    if not block.soft and _applies_to_request(block, safe_method)
                ]
                soft_blocked = not safe_method and bool(soft)
                hard_blocked = not has_credentials and bool(hard)
                if soft_blocked or hard_blocked:
                    error = IpBlocked(details={"ip": ip})
                    return _blocked_ip_response(
                        request,
                        error,
                        (soft or hard)[0] if (soft or hard) else None,
                    )
        return self.get_response(request)

    @staticmethod
    def _has_credentials(request: HttpRequest) -> bool:
        """Return whether the request carries valid session, token, bot or bearer credentials."""
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_authenticated", False):
            return True
        authorization = request.headers.get("Authorization", "")
        scheme, _, token_key = authorization.partition(" ")
        lowered = scheme.casefold()
        if lowered == "token" and token_key:
            return ApiToken.objects.filter(
                key=token_key,
                revoked_at__isnull=True,
                expires_at__gt=timezone.now(),
                user__is_active=True,
                user__is_deleted=False,
            ).exists()
        if lowered == "bot" and token_key:
            return _has_valid_bot_credential(token_key)
        if lowered == "bearer" and token_key:
            try:
                return OAuth2IntrospectionAuthentication().authenticate(request) is not None  # type: ignore[arg-type]
            except AuthenticationFailed:
                return False
        return False
