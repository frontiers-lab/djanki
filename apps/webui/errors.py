"""Friendly browser pages for denied actions, blocks, protection and missing pages.

API callers keep the shared ``{"error": {...}}`` envelopes in
:mod:`apps.api.errors`. Browser routes use one template so a reader sees the
action, the reason and the next step (sign in, request an unblock, create the
page or search) instead of a bare status line.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext

from apps.core.namespaces import namespace_name
from apps.core.permissions import AccessDenial, can, denial
from apps.interface.services.messages import ui
from apps.webui.links import wiki_edit_url

_REASON_HEADINGS = {
    "anonymous": "Sign in to continue",
    "inactive": "This account is disabled",
    "blocked": "You are blocked from making this change",
    "permission": "You do not have permission to do that",
    "interface": "You do not have permission to edit the interface",
    "deleted": "This page has been deleted",
    "protection": "This page is protected",
    "cascading": "This page is protected through a template it uses",
    "read": "You do not have permission to read this page",
    "not_found": "This page does not exist",
}
"""English headings per denial reason.

These are rendered with ``gettext`` rather than the interface-message registry:
the registry remains reserved for customizable wiki UI text, while these headings
are internal error-page copy. ``gettext`` still translates them normally.
"""


def _action_label(action: str) -> str:
    """Return a translated verb for a permission action."""
    labels = {
        "edit": gettext("edit"),
        "create": gettext("create"),
        "move": gettext("move"),
        "delete": gettext("delete"),
        "restore": gettext("restore"),
        "protect": gettext("protect"),
        "upload": gettext("upload"),
        "edit_interface": gettext("edit the interface"),
        "read": gettext("read"),
    }
    return labels.get(action, action)


def _level_label(level: str | None) -> str:
    """Return a translated protection level, falling back to its stored value."""
    if level == "sysop":
        return gettext("administrator")
    if level == "autoconfirmed":
        return gettext("autoconfirmed")
    return level or gettext("protected")


def _page_title(page, fallback: str) -> str:
    """Return a namespace-prefixed title for ``page`` or the supplied fallback."""
    if page is not None:
        primary = getattr(page, "primary_title", None)
        if primary:
            prefix = namespace_name(getattr(page, "namespace", 0))
            return f"{prefix}:{primary}" if prefix else primary
    return fallback


def _detail_for(reason: str, action: str, level: str | None) -> str:
    """Return the translated explanatory sentence for one denial reason."""
    verb = _action_label(action)
    if reason == "anonymous":
        return gettext(
            "Sign in with an account that can %(action)s this page. Existing accounts "
            "keep their permissions and preferences."
        ) % {"action": verb}
    if reason == "inactive":
        return gettext("This account is disabled and cannot make changes.")
    if reason == "blocked":
        return gettext(
            "An active block prevents this action. You can ask for an unblock on your "
            "own talk page."
        )
    if reason == "interface":
        return gettext(
            "Editing pages in the MediaWiki namespace needs the interface-editing right."
        )
    if reason == "deleted":
        return gettext("The page has been deleted, so it cannot be changed until it is restored.")
    if reason == "protection":
        return gettext(
            "The page protection level is %(level)s. Sign in with an account that "
            "meets it, or contact an administrator."
        ) % {"level": _level_label(level)}
    if reason == "cascading":
        return gettext(
            "A template used by this page is protected at the %(level)s level, and that "
            "protection applies here."
        ) % {"level": _level_label(level)}
    if reason == "read":
        return gettext("This page is not public.")
    if reason == "not_found":
        return gettext(
            "There is no page at this title yet. You can create it or search for a "
            "similar title."
        )
    permission_messages = {
        "edit": ui("You do not have permission to edit this page."),
        "delete": ui("You do not have permission to delete this page."),
        "move": ui("You do not have permission to move this page."),
        "protect": ui("You do not have permission to protect this page."),
        "restore": ui("You do not have permission to restore this page."),
        "upload": ui("You do not have permission to upload files."),
        "edit_interface": ui("You do not have permission to edit the interface."),
    }
    if action in permission_messages:
        return permission_messages[action]
    return gettext("Your account does not have the permission required for this action.")


def _block_context(access: AccessDenial, request: HttpRequest) -> dict[str, object]:
    """Return the block detail fields and unblock link for a blocked denial."""
    block = access.block
    if access.reason != "blocked" or block is None:
        return {}
    context: dict[str, object] = {
        "block_reason": getattr(block, "reason", "") or "",
        "blocked_by_name": getattr(block, "blocked_by_name", "") or "",
        "block_expires_at": getattr(block, "expires_at", None),
    }
    if getattr(request.user, "is_authenticated", False):
        context["unblock_url"] = reverse(
            "wiki-user-talk",
            kwargs={"username": request.user.get_username()},
        )
    return context


def _render_error(
    request: HttpRequest,
    *,
    action: str,
    access: AccessDenial,
    status: int,
    target_title: str = "",
    message: str = "",
) -> HttpResponse:
    """Render the shared error template with the denial's links and details."""
    reason = access.reason
    context: dict[str, object] = {
        "error_title": gettext(_REASON_HEADINGS.get(reason, _REASON_HEADINGS["permission"])),
        "error_message": message or _detail_for(reason, action, access.required_level),
        "reason": reason,
        "action": action,
        "action_label": _action_label(action),
        "target_title": target_title,
        "required_level": access.required_level,
        "required_level_label": (
            _level_label(access.required_level) if access.required_level else ""
        ),
        "sign_in_url": (
            "" if getattr(request.user, "is_authenticated", False) else reverse("wiki-login")
        ),
        "page_url": (reverse("wiki-page", kwargs={"title": target_title}) if target_title else ""),
        "search_url": (
            f"{reverse('wiki-search')}?{urlencode({'q': target_title})}"
            if target_title and reason == "not_found"
            else ""
        ),
        "create_url": (
            wiki_edit_url(target_title)
            if target_title and reason == "not_found" and can(request.user, "edit")
            else ""
        ),
    }
    context.update(_block_context(access, request))
    return render(request, "webui/error.html", context, status=status)


def permission_denied(
    request: HttpRequest,
    action: str,
    page=None,
    *,
    title: str = "",
    namespace: int | None = None,
    title_key: str | None = None,
    target_title: str = "",
    message: str = "",
) -> HttpResponse:
    """Render the shared 403 page for a denied browser action.

    ``page`` is the resolved object when one exists; ``title``/``namespace``/
    ``title_key`` describe a creation target. ``target_title`` overrides the
    displayed title when the caller already holds a canonical form. The response
    always reports why the action failed, including an active block's stored
    reason and a protection level when those caused it.
    """
    access = denial(
        request.user,
        action,
        page,
        title=title or None,
        namespace=namespace,
        title_key=title_key,
    )
    if access is None:
        # The caller believed the action was denied; keep the page truthful even
        # if permissions changed between its check and this render.
        access = AccessDenial("permission")
    return _render_error(
        request,
        action=action,
        access=access,
        status=403,
        target_title=target_title or _page_title(page, title),
        message=message,
    )


def page_not_found(
    request: HttpRequest,
    *,
    action: str = "read",
    title: str = "",
    message: str = "",
) -> HttpResponse:
    """Render the shared 404 page with create and search links when possible.

    Read paths keep their existing privacy behaviour: this helper is used by
    browser action routes that already resolved a missing target, not by the
    page view's suppressed/deleted branches.
    """
    return _render_error(
        request,
        action=action,
        access=AccessDenial("not_found"),
        status=404,
        target_title=title,
        message=message,
    )
