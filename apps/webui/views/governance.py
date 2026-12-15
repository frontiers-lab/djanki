"""Native governance UI replacing the retired Django admin (issue #27).

``/admin/`` is deliberately not restored. Site configuration and the three
blacklists, account lifecycle, manual redirects, additional revision slots
and the binding/tag audit lists live here as ordinary permission-gated
special pages backed by the same services the API uses.
"""

from __future__ import annotations

import json
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext

from apps.core.constants import SlotRole
from apps.core.exceptions import DomainError, InvalidTitle, PageNotFound, RedirectLoop
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.core.models.tag import RevisionTag
from apps.core.models.title_binding import TitleBinding
from apps.core.permissions import can
from apps.core.services.pages import edit_page
from apps.core.services.redirects import remove_manual_redirect, set_manual_redirect
from apps.core.services.revisions import get_revision_state
from apps.core.services.site_config import EDITABLE_FIELDS, update_site_config
from apps.core.services.tags import apply_revision_tags, remove_revision_tags
from apps.core.services.titles import resolve_title
from apps.interface.services.messages import ui
from apps.property.models.category import CategoryBinding
from apps.user.exceptions import InvalidRegistration, InvalidUserRights
from apps.user.models import ApiToken, BotCredential, UserSession, WikiUser
from apps.user.services.accounts import create_account_by_admin, soft_delete_user
from apps.user.services.credentials import list_bot_credentials, revoke_bot_credential
from apps.user.services.sessions import list_active_sessions, revoke_all_sessions, revoke_session
from apps.user.services.tokens import revoke_all_api_tokens, revoke_api_token
from apps.webui.errors import permission_denied
from apps.webui.forms import AdminCreateAccountForm, RedirectForm, SiteConfigForm, SlotEditForm
from apps.webui.links import wiki_edit_url, wiki_properties_url


def _full_title(namespace: int, display: str) -> str:
    """Return a display title with its namespace prefix when needed."""
    from apps.core.namespaces import namespace_name

    name = namespace_name(namespace)
    return f"{name}:{display}" if name else display


def site_config_view(request) -> HttpResponse:
    """Render and save site configuration plus the DB blacklists.

    Requires ``core.manage_site_config`` for both reading and writing: the
    page exposes security-relevant switches and blacklist patterns.
    Environment blacklist layers are shown read-only because the UI cannot
    remove an operator-owned deployment setting.
    """
    if not can(request.user, "manage_site_config"):
        return permission_denied(request, "manage_site_config")
    config = SiteConfig.get_solo()
    if request.method == "POST":
        form = SiteConfigForm(request.POST)
        if form.is_valid():
            try:
                update_site_config(
                    actor=request.user,
                    values={field: form.cleaned_data[field] for field in EDITABLE_FIELDS},
                )
            except DomainError as exc:
                form.add_error(None, exc.message)
            else:
                messages.success(request, ui("Site configuration saved."))
                return redirect("wiki-special-site-config")
    else:
        form = SiteConfigForm(initial={field: getattr(config, field) for field in EDITABLE_FIELDS})
    return render(
        request,
        "webui/special/site_config.html",
        {
            "form": form,
            "config": config,
            "env_blacklists": {
                "title": getattr(settings, "DJANKI_TITLE_BLACKLIST", "") or "",
                "username": getattr(settings, "DJANKI_USERNAME_BLACKLIST", "") or "",
                "spam": getattr(settings, "DJANKI_SPAM_BLACKLIST", "") or "",
            },
        },
    )


def _account_context(request, target: WikiUser | None) -> dict[str, object]:
    """Build the account-admin context for ``target`` (no secrets, ever)."""
    context: dict[str, object] = {
        "create_form": AdminCreateAccountForm(),
        "query": request.GET.get("user", ""),
        "target": target,
        "tokens": [],
        "bot_credentials": [],
        "sessions": [],
    }
    if target is not None:
        context["tokens"] = list(
            ApiToken.objects.filter(user=target).order_by("-created_at", "-pk")[:50]
        )
        context["bot_credentials"] = list(list_bot_credentials(target)[:50])
        context["sessions"] = list(list_active_sessions(target)[:50])
    return context


def account_admin_view(request) -> HttpResponse:
    """Administer account lifecycle and other users' credentials.

    Requires ``user.change_user_rights``. Supports creating an account for
    someone else, soft-deleting an account, and revoking another user's
    API tokens, bot credentials and browser sessions one by one. Token keys
    and credential secrets are never rendered.
    """
    if not can(request.user, "change_user_rights"):
        return permission_denied(request, "change_user_rights")
    if request.method == "POST":
        return _account_admin_post(request)
    target = None
    query = (request.GET.get("user") or "").strip()
    if query:
        target = WikiUser.objects.filter(username__iexact=query).first()
        if target is None:
            messages.error(request, gettext("No account has that username."))
    return render(request, "webui/special/account_admin.html", _account_context(request, target))


def _account_admin_post(request) -> HttpResponse:
    """Dispatch one account-admin POST action and redirect back to the target."""
    action = (request.POST.get("action") or "").strip()
    username = (request.POST.get("username") or "").strip()
    try:
        if action == "create":
            form = AdminCreateAccountForm(request.POST)
            if not form.is_valid():
                context = _account_context(request, None)
                context["create_form"] = form
                return render(request, "webui/special/account_admin.html", context, status=400)
            created = create_account_by_admin(
                actor=request.user,
                username=form.cleaned_data["username"],
                password=form.cleaned_data["password"],
                email=form.cleaned_data["email"],
            )
            messages.success(
                request,
                gettext("Account %(username)s created.") % {"username": created.username},
            )
            username = created.username
        else:
            target = WikiUser.objects.filter(username__iexact=username).first()
            if target is None:
                raise InvalidRegistration("No account has that username.")
            if action == "delete":
                soft_delete_user(
                    user=target,
                    actor=request.user,
                    reason=(request.POST.get("reason") or "").strip(),
                )
                messages.success(request, ui("Account deleted."))
            elif action == "revoke_token":
                token = ApiToken.objects.filter(
                    pk=request.POST.get("token_id"), user=target
                ).first()
                if token is None:
                    raise InvalidRegistration("That token does not belong to this account.")
                revoke_api_token(token, actor=request.user, reason="admin_revoked")
                messages.success(request, ui("Token revoked."))
            elif action == "revoke_bot":
                credential = BotCredential.objects.filter(
                    credential_id=request.POST.get("credential_id"), user=target
                ).first()
                if credential is None:
                    raise InvalidRegistration(
                        "That bot credential does not belong to this account."
                    )
                revoke_bot_credential(credential_id=credential.credential_id, actor=request.user)
                messages.success(request, ui("Bot credential revoked."))
            elif action == "revoke_session":
                row = UserSession.objects.filter(
                    pk=request.POST.get("session_id"), user=target
                ).first()
                if row is None:
                    raise InvalidRegistration("That session does not belong to this account.")
                revoke_session(row, actor=request.user, reason="admin_revoked")
                messages.success(request, ui("Session revoked."))
            elif action == "revoke_all_tokens":
                count = revoke_all_api_tokens(target, reason="admin_revoked")
                messages.success(request, gettext("%(count)s token(s) revoked.") % {"count": count})
            elif action == "revoke_all_bots":
                count = 0
                for credential in BotCredential.objects.filter(
                    user=target, revoked_at__isnull=True
                ):
                    revoke_bot_credential(
                        credential_id=credential.credential_id, actor=request.user
                    )
                    count += 1
                messages.success(
                    request,
                    gettext("%(count)s bot credential(s) revoked.") % {"count": count},
                )
            elif action == "revoke_all_sessions":
                count = revoke_all_sessions(target, actor=request.user, reason="admin_revoked")
                messages.success(
                    request, gettext("%(count)s session(s) revoked.") % {"count": count}
                )
            else:
                messages.error(request, gettext("Unknown action."))
    except (DomainError, InvalidRegistration, InvalidUserRights) as exc:
        messages.error(request, getattr(exc, "message", str(exc)))
    url = reverse("wiki-special-account-admin")
    if username:
        url = f"{url}?user={username}"
    return HttpResponseRedirect(url)


def redirects_view(request) -> HttpResponse:
    """List manual redirects and create, retarget or remove them.

    Listing needs the read right; every mutation goes through the redirect
    service and therefore the ordinary edit permission checks.
    """
    if not can(request.user, "read"):
        return HttpResponseForbidden(ui("You may not read this wiki."))
    form = RedirectForm(
        initial={
            "source_title": request.GET.get("source", ""),
            "target_title": request.GET.get("target", ""),
        }
    )
    if request.method == "POST":
        if not can(request.user, "edit"):
            return permission_denied(request, "edit")
        action = (request.POST.get("action") or "save").strip()
        form = RedirectForm(request.POST)
        try:
            if action == "remove":
                source_title = (request.POST.get("source_title") or "").strip()
                remove_manual_redirect(
                    actor=request.user,
                    source_title=source_title,
                    reason=(request.POST.get("reason") or "").strip(),
                )
                messages.success(request, ui("Redirect removed."))
                return redirect("wiki-special-redirects")
            if form.is_valid():
                page = set_manual_redirect(
                    actor=request.user,
                    source_title=form.cleaned_data["source_title"],
                    target_title=form.cleaned_data["target_title"],
                    reason=form.cleaned_data["reason"],
                )
                messages.success(request, ui("Redirect saved."))
                title = _full_title(page.namespace, page.primary_title or "")
                return HttpResponseRedirect(
                    f"{reverse('wiki-page', kwargs={'title': title})}?redirect=no"
                )
        except (DomainError, InvalidTitle, PageNotFound, RedirectLoop) as exc:
            form.add_error(None, getattr(exc, "message", str(exc)))
    query = (request.GET.get("q") or "").strip()
    from apps.special.services.visibility import apply_visibility

    queryset = (
        apply_visibility(
            request.user,
            apply_visibility(
                request.user,
                Page.objects.filter(is_deleted=False, redirect_target__isnull=False),
            ),
            lookup="redirect_target",
        )
        .select_related("redirect_target")
        .order_by("pk")
    )
    rows = []
    for page in queryset[:500]:
        source = _full_title(page.namespace, page.primary_title or f"Page {page.pk}")
        target_page = page.redirect_target
        target = (
            _full_title(target_page.namespace, target_page.primary_title or "")
            if target_page is not None
            else ""
        )
        if (
            query
            and query.casefold() not in source.casefold()
            and (query.casefold() not in target.casefold())
        ):
            continue
        rows.append({"page": page, "source": source, "target": target})
    page_obj = Paginator(rows, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "webui/special/redirects.html",
        {"form": form, "rows": list(page_obj), "page_obj": page_obj, "q": query},
    )


def slots_view(request, title: str) -> HttpResponse:
    """Show every slot of a page and edit additional named slots.

    ``main`` and ``properties`` are listed read-only with links to their
    dedicated editors; any other role can be added, edited or removed here.
    Writes are ordinary revisions through ``edit_page`` with ``base_revid``.
    """
    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc
    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404
    canonical = _full_title(
        resolution.canonical_binding.namespace, resolution.canonical_binding.display_title
    )
    if resolution.is_alias or resolution.is_redirect:
        return HttpResponseRedirect(reverse("wiki-slots", kwargs={"title": canonical}))
    revision = page.current_revision
    if revision is None:
        raise Http404
    if request.method == "POST":
        if not can(request.user, "edit", page):
            return permission_denied(request, "edit", page, target_title=canonical)
        action = (request.POST.get("action") or "save").strip()
        form = SlotEditForm(request.POST)
        try:
            if action == "remove":
                role = (request.POST.get("role") or "").strip()
                edit_page(
                    page_id=page.pk,
                    author=request.user,
                    base_revid=int(request.POST.get("base_revid") or 0),
                    remove_slots=[role],
                    comment=(request.POST.get("comment") or "").strip() or f"Remove slot {role}",
                )
                messages.success(request, ui("Slot removed."))
                return redirect("wiki-slots", title=canonical)
            if form.is_valid():
                role = form.cleaned_data["role"].strip()
                if role in {str(SlotRole.MAIN), str(SlotRole.PROPERTIES)}:
                    form.add_error("role", gettext("Use the dedicated editor for that slot."))
                else:
                    value: object = form.cleaned_data["value"]
                    if form.cleaned_data["content_model"] == "json" and isinstance(value, str):
                        value = json.loads(value) if value.strip() else None
                    edit_page(
                        page_id=page.pk,
                        author=request.user,
                        base_revid=form.cleaned_data["base_revid"],
                        additional_slots={role: (form.cleaned_data["content_model"], value)},
                        comment=form.cleaned_data["comment"] or f"Edit slot {role}",
                    )
                    messages.success(request, ui("Slot saved."))
                    return redirect("wiki-slots", title=canonical)
        except (DomainError, ValueError) as exc:
            form.add_error(None, getattr(exc, "message", str(exc)))
        status = 400
    else:
        form = SlotEditForm(initial={"base_revid": revision.pk, "content_model": "text"})
        status = 200
    state = get_revision_state(revision)
    slots = [
        {
            "role": role,
            "content_model": content.content_model,
            "size": content.size,
            "text": content.text,
            "is_required": role in {str(SlotRole.MAIN), str(SlotRole.PROPERTIES)},
        }
        for role, content in sorted(state.items())
    ]
    return render(
        request,
        "webui/slots.html",
        {
            "title": canonical,
            "page": page,
            "revision": revision,
            "slots": slots,
            "form": form,
            "can_edit": can(request.user, "edit", page),
            "edit_url": wiki_edit_url(canonical),
            "properties_url": wiki_properties_url(canonical),
        },
        status=status,
    )


def binding_history_view(request) -> HttpResponse:
    """Audit title/category binding history, including released rows.

    Requires ``core.manage_site_config``: released bindings reveal former
    titles and memberships. Filter by a title substring and binding kind.
    """
    if not can(request.user, "manage_site_config"):
        return permission_denied(request, "manage_site_config")
    kind = (request.GET.get("kind") or "title").strip()
    if kind not in {"title", "category"}:
        kind = "title"
    query = (request.GET.get("q") or "").strip()
    queryset: Any
    if kind == "title":
        queryset = TitleBinding.objects.select_related(
            "page", "created_revision", "released_revision"
        ).order_by("-id")
        if query:
            queryset = queryset.filter(display_title__icontains=query)
    else:
        queryset = CategoryBinding.objects.select_related(
            "page", "created_revision", "released_revision"
        ).order_by("-id")
        if query:
            queryset = queryset.filter(display_title__icontains=query)
    page_obj = Paginator(queryset, 50).get_page(request.GET.get("page"))
    rows = [
        {
            "binding": binding,
            "page_title": _full_title(
                binding.page.namespace, binding.page.primary_title or f"Page {binding.page_id}"
            ),
            "is_primary": getattr(binding, "is_primary", None),
        }
        for binding in page_obj
    ]
    return render(
        request,
        "webui/special/binding_history.html",
        {"kind": kind, "q": query, "rows": rows, "page_obj": page_obj},
    )


def tag_audit_view(request) -> HttpResponse:
    """List revision-tag applications with who applied each tag and when.

    Requires ``core.manage_change_tags``. Filter by tag name or applier.
    """
    if not can(request.user, "manage_change_tags"):
        return permission_denied(request, "manage_change_tags")
    tag = (request.GET.get("tag") or "").strip()
    user = (request.GET.get("user") or "").strip()
    queryset = RevisionTag.objects.select_related(
        "tag", "revision", "revision__page", "applied_by"
    ).order_by("-applied_at", "-id")
    if tag:
        queryset = queryset.filter(tag__name=tag)
    if user:
        queryset = queryset.filter(applied_by_name__iexact=user)
    page_obj = Paginator(queryset, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "webui/special/tag_audit.html",
        {"tag": tag, "user": user, "rows": list(page_obj), "page_obj": page_obj},
    )


def revision_tags_view(request, revision_id: int) -> HttpResponse:
    """POST: add or remove change tags on an existing revision (issue #27)."""
    if request.method != "POST":
        return HttpResponseForbidden(ui("Use the history page to change tags."))
    try:
        revision = Revision.objects.select_related("page").get(pk=revision_id)
    except Revision.DoesNotExist as exc:
        raise Http404 from exc
    if not can(request.user, "apply_change_tags"):
        return permission_denied(request, "apply_change_tags")
    names = (request.POST.get("tags") or "").strip()
    action = (request.POST.get("action") or "add").strip()
    try:
        if action == "remove":
            remove_revision_tags(revision, names, request.user)
            messages.success(request, ui("Tags removed."))
        else:
            apply_revision_tags(revision, names, request.user)
            messages.success(request, ui("Tags applied."))
    except DomainError as exc:
        messages.error(request, exc.message)
    title = _full_title(revision.page.namespace, revision.page.primary_title or "")
    return HttpResponseRedirect(reverse("wiki-history", kwargs={"title": title}))


def _safe_next(request, default: str) -> str:
    """Return the posted ``next`` URL when same-origin, else ``default``."""
    from django.utils.http import url_has_allowed_host_and_scheme

    target = request.POST.get("next") or default
    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return default
    return target


def suppress_page_view(request, page_id: int) -> HttpResponse:
    """POST: set or clear page-level suppression through the core service."""
    if request.method != "POST":
        return HttpResponseForbidden(ui("Use the page menu to change suppression."))
    page = Page.objects.filter(pk=page_id).first()
    if page is None:
        raise Http404
    if not can(request.user, "suppress", page):
        return permission_denied(request, "suppress", page)
    raw = (request.POST.get("suppressed") or "").strip().lower()
    if raw not in {"true", "false", "1", "0"}:
        messages.error(request, gettext("suppressed must be true or false."))
    else:
        from apps.core.services.pages import suppress_page

        try:
            suppress_page(
                page_id=page.pk,
                author=request.user,
                suppressed=raw in {"true", "1"},
                base_revid=page.current_revision_id,
                reason=(request.POST.get("reason") or "").strip(),
            )
        except DomainError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(
                request,
                (
                    ui("The page was suppressed.")
                    if raw in {"true", "1"}
                    else ui("The page was unsuppressed.")
                ),
            )
    title = _full_title(page.namespace, page.primary_title or "")
    return HttpResponseRedirect(_safe_next(request, reverse("wiki-page", kwargs={"title": title})))


def revision_deleted_view(request, revision_id: int) -> HttpResponse:
    """POST: set or clear a revision's deleted flag through the core service."""
    if request.method != "POST":
        return HttpResponseForbidden(ui("Use the history page to change visibility."))
    revision = Revision.objects.select_related("page").filter(pk=revision_id).first()
    if revision is None:
        raise Http404
    if not can(request.user, "delete", revision.page):
        return permission_denied(request, "delete", revision.page)
    raw = (request.POST.get("deleted") or "").strip().lower()
    if raw not in {"true", "false", "1", "0"}:
        messages.error(request, gettext("deleted must be true or false."))
    else:
        from apps.core.services.pages import set_revision_deleted

        try:
            set_revision_deleted(
                revision_id=revision.pk,
                author=request.user,
                deleted=raw in {"true", "1"},
                base_revid=revision.page.current_revision_id,
                reason=(request.POST.get("reason") or "").strip(),
            )
        except DomainError as exc:
            messages.error(request, exc.message)
        else:
            messages.success(
                request,
                (
                    ui("The revision was deleted.")
                    if raw in {"true", "1"}
                    else ui("The revision was restored.")
                ),
            )
    title = _full_title(revision.page.namespace, revision.page.primary_title or "")
    return HttpResponseRedirect(
        _safe_next(request, reverse("wiki-history", kwargs={"title": title}))
    )
