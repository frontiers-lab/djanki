"""Special pages for user rights and block management."""

from __future__ import annotations

import ipaddress
import re

from django.contrib import messages
from django.contrib.auth.models import Group
from django.db.models import Count
from django.http import HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext
from apps.interface.services.messages import ui as _

from apps.core.permissions import can, can_view_hidden_block
from apps.user.exceptions import (
    BlockNotFound,
    InvalidBlock,
    InvalidUserRename,
    InvalidUserRights,
    UserNotFound,
)
from apps.user.models import Block, GroupGrant, WikiUser
from apps.user.services.blocks import (
    block_ip,
    block_user,
    unblock_block,
    unblock_ip,
    unblock_user,
)
from apps.user.services.rename import rename_user
from apps.user.services.rights import (
    GROUP_METADATA,
    assignable_group_options,
    change_user_groups,
    user_rights_state,
)
from apps.webui.forms import BlockForm, RenameUserForm, UnblockForm, UserRightsForm


def _forbidden(message: str) -> HttpResponse:
    """Return a short permission-denied response."""
    return HttpResponseForbidden(message)


def user_rights_view(request: HttpRequest) -> HttpResponse:
    """Load an account, show its groups and save the checked set."""
    if not can(request.user, "change_user_rights"):
        return _forbidden(_("You may not change user rights."))

    username = request.POST.get("user") or request.GET.get("user") or ""
    target = (
        WikiUser.objects.filter(username__iexact=username, is_deleted=False).first()
        if username
        else None
    )
    allowed = {option["name"] for option in assignable_group_options(request.user)}
    current: set[str] = set()
    selected: set[str] = set()
    if target is not None:
        current = set(target.groups.filter(name__in=allowed).values_list("name", flat=True))
        selected = current

    if request.method == "POST":
        form = UserRightsForm(request.POST, actor=request.user)
        if target is None:
            form.add_error("user", _("No such account."))
        elif form.is_valid():
            selected = set(form.cleaned_data["groups"])
            add = selected - current
            if form.cleaned_data.get("apply_expiry_to_retained") or form.cleaned_data.get(
                "expires"
            ):
                # Re-granting a retained group updates its expiry in place.
                add |= selected & current
            remove = current - selected
            try:
                change_user_groups(
                    target=target,
                    actor=request.user,
                    add=add,
                    remove=remove,
                    reason=form.cleaned_data["reason"],
                    expires_at=form.cleaned_data["expires"],
                )
            except InvalidUserRights as exc:
                form.add_error(None, exc.message)
            else:
                messages.success(request, _("The user rights were changed."))
                return redirect(f"{reverse('wiki-special-user-rights')}?user={target.username}")
        else:
            selected = set(request.POST.getlist("groups"))
    else:
        form = UserRightsForm(
            initial=(
                {"user": target.username, "groups": sorted(selected)} if target is not None else {}
            ),
            actor=request.user,
        )

    state = user_rights_state(target) if target is not None else None
    grants_by_group = (state or {}).get("grants", {}) if target is not None else {}
    group_options = [
        {
            **option,
            "selected": option["name"] in selected,
            "expires_at": (grants_by_group.get(option["name"]) or {}).get("expires_at"),
            "has_grant": option["name"] in grants_by_group,
        }
        for option in assignable_group_options(request.user)
    ]
    grant_query = (
        GroupGrant.objects.filter(user=target)
        .select_related("group", "granted_by", "revoked_by")
        .order_by("-granted_at", "-id")[:50]
        if target is not None
        else []
    )
    grants = [
        {
            "grant": grant,
            "group_label": (
                gettext(GROUP_METADATA[grant.group.name].label)
                if grant.group.name in GROUP_METADATA
                else grant.group.name
            ),
        }
        for grant in grant_query
    ]
    return render(
        request,
        "webui/special/user_rights.html",
        {
            "form": form,
            "target": target,
            "username": username,
            "state": state,
            "grants": grants,
            "group_options": group_options,
        },
    )


def rename_user_view(request: HttpRequest) -> HttpResponse:
    """Rename an account, optionally moving its user and user-talk pages.

    The page shows the resolved account before saving, reports service validation
    errors on the form, and renders a summary after a successful rename.
    """
    if not can(request.user, "change_user_rights"):
        return _forbidden(_("You may not change user rights."))

    form = RenameUserForm(request.POST or None)
    target = None
    result = None
    requested = (request.POST.get("user") or request.GET.get("user") or "").strip()
    if requested:
        target = WikiUser.objects.filter(username__iexact=requested).first()

    if request.method == "POST" and form.is_valid():
        requested = form.cleaned_data["user"].strip()
        target = WikiUser.objects.filter(username__iexact=requested).first()
        if target is None:
            form.add_error("user", _("No account by that name."))
        else:
            try:
                result = rename_user(
                    user=target,
                    new_username=form.cleaned_data["new_username"],
                    performer=request.user,
                    reason=form.cleaned_data["reason"],
                    move_pages=form.cleaned_data["move_pages"],
                )
            except (InvalidUserRename, UserNotFound) as exc:
                form.add_error(None, exc.message)
            else:
                target = result.user
                messages.success(request, _("The account was renamed."))
                form = RenameUserForm()

    return render(
        request,
        "webui/special/rename_user.html",
        {
            "form": form,
            "target": target,
            "result": result,
            "username": requested,
        },
    )


def group_rights_view(request: HttpRequest) -> HttpResponse:
    """Render the group-by-permission matrix."""
    if not can(request.user, "read"):
        return _forbidden(_("You may not read this wiki."))

    groups = list(
        Group.objects.prefetch_related("permissions")
        .annotate(member_count=Count("user"))
        .order_by("name")
    )
    rows = []
    for group in groups:
        metadata = GROUP_METADATA.get(group.name)
        rows.append(
            {
                "name": group.name,
                "label": gettext(metadata.label) if metadata else group.name,
                "description": gettext(metadata.description) if metadata else "",
                "implicit": metadata.implicit if metadata else False,
                "members": group.member_count,
                "permissions": sorted(
                    f"{permission.content_type.app_label}.{permission.codename}"
                    for permission in group.permissions.all()
                ),
            }
        )
    return render(
        request,
        "webui/special/group_rights.html",
        {"rows": rows, "everyone": GROUP_METADATA["*"]},
    )


def _form_restrictions(cleaned: dict) -> list[dict] | None:
    """Translate the block form's restriction inputs into service input.

    Returns ``None`` when no restriction was supplied, which keeps the block
    sitewide. Page titles are split on newlines or commas and normalized by the
    block service.
    """
    restrictions: list[dict] = []
    for action in cleaned.get("action_restrictions") or []:
        restrictions.append({"kind": "action", "value": action})
    for raw in re.split(r"[\n,]+", cleaned.get("page_restrictions") or ""):
        title = raw.strip()
        if title:
            restrictions.append({"kind": "page", "value": title})
    for namespace in cleaned.get("namespace_restrictions") or []:
        restrictions.append({"kind": "namespace", "value": namespace})
    return restrictions or None


def _resolve_target(value: str):
    """Resolve a username, IP address or CIDR range for block actions.

    Returns:
        ``("user", user)``, ``("ip", address)`` or ``("range", cidr)``.

    Raises:
        InvalidBlock: If the value matches none of the three forms.
    """
    user = WikiUser.objects.filter(username__iexact=value, is_deleted=False).first()
    if user is not None:
        return "user", user
    try:
        return "ip", str(ipaddress.ip_address(value))
    except ValueError:
        pass
    try:
        return "range", Block.normalize_range(value)
    except ValueError as exc:
        raise InvalidBlock("Enter a username, an IP address or a CIDR range.") from exc


def _active_blocks(kind: str, target) -> list[Block]:
    """Return the active blocks for a resolved target."""
    if kind == "user":
        return list(
            Block.active_for(target)
            .select_related("target", "blocked_by")
            .prefetch_related("restrictions")
        )
    if kind == "ip":
        return Block.active_blocks_for_ip(target)
    return list(Block.active().filter(target_range=target).prefetch_related("restrictions"))


_BLOCK_ID_RE = re.compile(r"^#?(\d+)$")


def _parse_block_id(value: str) -> int | None:
    """Return the numeric block id encoded as ``123`` or ``#123``."""
    match = _BLOCK_ID_RE.match((value or "").strip())
    return int(match.group(1)) if match else None


def _block_by_id(block_id: int) -> Block | None:
    """Return an active block by id, or ``None`` when absent or inactive."""
    block = (
        Block.objects.select_related("target", "blocked_by")
        .prefetch_related("restrictions")
        .filter(pk=block_id)
        .first()
    )
    return block if block is not None and block.is_active else None


def _block_history(kind: str, target) -> list[Block]:
    """Return every block row for a target, including lifted and expired ones."""
    if kind == "user":
        queryset = Block.objects.filter(target=target)
    elif kind == "ip":
        queryset = Block.objects.filter(target_ip=target)
    else:
        queryset = Block.objects.filter(target_range=target)
    return list(
        queryset.select_related("target", "blocked_by", "unblocked_by")
        .prefetch_related("restrictions")
        .order_by("-start_at", "-id")[:100]
    )


def _redact_blocks(blocks: list[Block], user) -> list[Block]:
    """Mark each block's target visibility for the requesting user.

    Templates must still use ``display_target_for(user)``; this annotation is a
    second guard so a view that renders a target directly cannot leak a hidden
    username by accident.
    """
    for block in blocks:
        setattr(block, "hidden_for_caller", not can_view_hidden_block(user, block))
    return blocks


def block_view(request: HttpRequest) -> HttpResponse:
    """Place a block on a user, IP address or range."""
    if not can(request.user, "block"):
        return _forbidden(_("You may not block users."))

    initial = {"target": request.GET.get("target", "")}
    form = BlockForm(request.POST or None, initial=initial)
    active: list[Block] = []
    target_label = request.GET.get("target", "")
    resolved = None

    if request.method == "POST" and form.is_valid():
        value = form.cleaned_data["target"].strip()
        target_label = value
        try:
            resolved = _resolve_target(value)
        except InvalidBlock as exc:
            form.add_error("target", exc.message)
        else:
            kind, target = resolved
            restrictions = _form_restrictions(form.cleaned_data)
            if kind == "user" and form.cleaned_data["soft"]:
                form.add_error("soft", _("Soft blocks only apply to IP addresses and ranges."))
            elif kind != "user" and (
                form.cleaned_data["hide_user"] or form.cleaned_data["allow_usertalk"]
            ):
                form.add_error(
                    None,
                    _("Hiding a user and talk-page exceptions only apply to user targets."),
                )
            else:
                try:
                    if kind == "user":
                        block_user(
                            target=target,
                            blocked_by=request.user,
                            reason=form.cleaned_data["reason"],
                            expires_at=form.cleaned_data["expires"],
                            autoblock=form.cleaned_data["autoblock"],
                            no_create=form.cleaned_data["no_create"],
                            noemail=form.cleaned_data["noemail"],
                            allow_usertalk=form.cleaned_data["allow_usertalk"],
                            hide_user=form.cleaned_data["hide_user"],
                            restrictions=restrictions,
                        )
                    else:
                        kwargs = {
                            "blocked_by": request.user,
                            "reason": form.cleaned_data["reason"],
                            "expires_at": form.cleaned_data["expires"],
                            "autoblock": form.cleaned_data["autoblock"],
                            "no_create": form.cleaned_data["no_create"],
                            "noemail": form.cleaned_data["noemail"],
                            "soft": form.cleaned_data["soft"],
                            "restrictions": restrictions,
                        }
                        if kind == "ip":
                            block_ip(ip=target, **kwargs)
                        else:
                            block_ip(range=target, **kwargs)
                except InvalidBlock as exc:
                    form.add_error(None, exc.message)
                else:
                    messages.success(request, _("The block was placed."))
                    return redirect(reverse("wiki-special-listing", kwargs={"listing": "blocks"}))

    history: list[Block] = []
    if resolved is not None:
        active = _active_blocks(*resolved)
        history = _block_history(*resolved)
    elif target_label:
        try:
            resolved_target = _resolve_target(target_label)
            active = _active_blocks(*resolved_target)
            history = _block_history(*resolved_target)
        except InvalidBlock:
            active = []

    return render(
        request,
        "webui/special/block.html",
        {
            "form": form,
            "active": _redact_blocks(active, request.user),
            "history": _redact_blocks(history, request.user),
            "target_label": target_label,
            "can_hide_user": can(request.user, "hide_user"),
        },
    )


def unblock_view(request: HttpRequest) -> HttpResponse:
    """Lift active blocks by target or by a numeric ``#123`` block id."""
    if not can(request.user, "unblock"):
        return _forbidden(_("You may not unblock users."))

    requested_id = request.GET.get("id", "")
    initial_target = f"#{requested_id}" if requested_id else request.GET.get("target", "")
    form = UnblockForm(request.POST or None, initial={"target": initial_target})
    active: list[Block] = []
    target_label = initial_target

    if request.method == "POST" and form.is_valid():
        value = form.cleaned_data["target"].strip()
        target_label = value
        block_id = _parse_block_id(value)
        reason = form.cleaned_data["reason"]
        if block_id is not None:
            try:
                lifted = unblock_block(
                    block_id=block_id,
                    unblocked_by=request.user,
                    reason=reason,
                )
            except (BlockNotFound, InvalidBlock) as exc:
                form.add_error("target", exc.message)
            else:
                if lifted:
                    messages.success(request, _("The block was lifted."))
                else:
                    messages.info(request, _("There was no active block for that target."))
                return redirect(reverse("wiki-special-listing", kwargs={"listing": "blocks"}))
        else:
            try:
                kind, target = _resolve_target(value)
            except InvalidBlock as exc:
                form.add_error("target", exc.message)
            else:
                if kind == "user":
                    lifted = unblock_user(
                        target=target,
                        unblocked_by=request.user,
                        reason=reason,
                    )
                elif kind == "ip":
                    lifted = unblock_ip(unblocked_by=request.user, reason=reason, ip=target)
                else:
                    lifted = unblock_ip(unblocked_by=request.user, reason=reason, range=target)
                if lifted:
                    messages.success(request, _("The block was lifted."))
                else:
                    messages.info(request, _("There was no active block for that target."))
                return redirect(reverse("wiki-special-listing", kwargs={"listing": "blocks"}))

    history = []
    if target_label:
        block_id = _parse_block_id(target_label)
        if block_id is not None:
            block = _block_by_id(block_id)
            active = [block] if block is not None else []
            history = [block] if block is not None else []
        else:
            try:
                resolved_target = _resolve_target(target_label)
                active = _active_blocks(*resolved_target)
                history = _block_history(*resolved_target)
            except InvalidBlock:
                active = []

    return render(
        request,
        "webui/special/unblock.html",
        {
            "form": form,
            "active": _redact_blocks(active, request.user),
            "history": _redact_blocks(history, request.user),
            "target_label": target_label,
            "can_hide_user": can(request.user, "hide_user"),
        },
    )
