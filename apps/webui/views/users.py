"""Account self-service, contributions and wiki-mediated email."""

from __future__ import annotations

import ipaddress
import uuid
from datetime import timedelta
from typing import Any
from urllib.parse import urljoin

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.tokens import default_token_generator
from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.utils.translation import gettext
from apps.interface.services.gadgets import gadget_choices, selected_gadget_names
from apps.interface.services.messages import ui as _
from django.views.decorators.http import require_GET
from zoneinfo import ZoneInfo

from apps.core.exceptions import ContentValidationError
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import is_known_namespace, namespace_name, namespaces_info
from apps.core.permissions import can, can_view_deleted
from apps.core.selectors import active_primary_bindings_prefetch
from apps.echo.services.notifications import (
    get_notification_preference,
    update_notification_preference,
)
from apps.user.exceptions import (
    EmailUnavailable,
    InvalidEmailToken,
    InvalidPreferences,
    InvalidTOTPCode,
    InvalidTOTPPassword,
    TOTPAlreadyEnabled,
    TOTPNotEnabled,
    TOTPNotStarted,
)
from apps.user.middleware import client_ip
from apps.user.models import (
    ApiToken,
    AuthEvent,
    BotCredential,
    UserPreferences,
    UserSession,
    UserTOTP,
    WikiUser,
)
from apps.user.services.email import (
    confirm_email,
    email_available,
    send_email_confirmation,
    send_password_reset,
    send_user_email,
)
from apps.user.services.preferences import (
    get_preferences,
    update_preferences,
)
from apps.user.services.rights import user_rights_state
from apps.user.services.totp import (
    confirm_enrollment,
    disable_totp,
    enrollment_uri,
    regenerate_recovery_codes,
    start_enrollment,
)
from apps.user.services.sessions import (
    list_active_sessions,
    on_password_changed,
    revoke_all_sessions,
    revoke_session,
)
from apps.user.services.audit import (
    EVENT_PASSWORD_RESET_REQUESTED,
    EVENT_PASSWORD_RESET_THROTTLED,
    is_password_reset_throttled,
    record_auth_event,
)
from apps.user.services.contributions import (
    ContributionFilters,
    contributions_queryset,
    resolve_contribution_bounds,
)
from apps.user.services.credentials import (
    create_bot_credential,
    list_bot_credentials,
    revoke_bot_credential,
)
from apps.user.services.tokens import (
    create_api_token,
    revoke_all_api_tokens,
    revoke_api_token,
    rotate_api_token,
)
from apps.user.services.watchlist import (
    issue_watchlist_feed_token,
    revoke_watchlist_feed_token,
)
from apps.webui.captcha import (
    captcha_enabled,
    captcha_question,
    validate_captcha_form,
)
from apps.webui.forms import (
    ApiTokenCreateForm,
    BotCredentialCreateForm,
    ChangePasswordForm,
    EmailAddressForm,
    EmailUserForm,
    PasswordResetRequestForm,
    PreferencesEmailForm,
    PreferencesGadgetsForm,
    PreferencesNotificationsForm,
    PreferencesProfileForm,
    PreferencesRecentChangesForm,
    PreferencesWatchlistForm,
    SetPasswordForm,
    TOTPCodeForm,
    TOTPDisableForm,
    TOTPRegenerateForm,
    token_day_choices,
)

PREFERENCES_SECTIONS = (
    "profile",
    "recent-changes",
    "watchlist",
    "notifications",
    "gadgets",
    "email",
    "password",
    "security",
    "sessions",
    "tokens",
)


def _login_redirect(request: HttpRequest) -> HttpResponse:
    """Send an anonymous reader to the sign-in page with a safe next target."""
    target = reverse("wiki-login")
    return HttpResponseRedirect(f"{target}?next={request.get_full_path()}")


def _absolute(request: HttpRequest, name: str, **kwargs) -> str:
    """Return an absolute URL, honoring ``DJANKI_SITE_URL`` outside a request."""
    path = reverse(name, kwargs=kwargs)
    configured = getattr(settings, "DJANKI_SITE_URL", "")
    if configured:
        return urljoin(configured.rstrip("/") + "/", path.lstrip("/"))
    return request.build_absolute_uri(path)


def _apply_session_preferences(request: HttpRequest, preferences: UserPreferences) -> None:
    """Copy language, direction and timezone preferences into the session."""
    if preferences.language:
        request.session["_language"] = preferences.language
    else:
        request.session.pop("_language", None)
    if preferences.text_direction:
        request.session["_text_direction"] = preferences.text_direction
    else:
        request.session.pop("_text_direction", None)
    if preferences.timezone:
        request.session["djanki_timezone"] = preferences.timezone
        timezone.activate(ZoneInfo(preferences.timezone))
    else:
        request.session.pop("djanki_timezone", None)
        timezone.deactivate()


def _profile_forms(preferences: UserPreferences) -> dict[str, object]:
    """Build the five preference-section forms from stored values."""
    return {
        "profile_form": PreferencesProfileForm(
            initial={
                "real_name": preferences.user.real_name,
                "signature": preferences.signature,
                "language": preferences.language,
                "text_direction": preferences.text_direction,
                "timezone": preferences.timezone,
            }
        ),
        "recent_changes_form": PreferencesRecentChangesForm(
            initial={
                "days": preferences.rc_days,
                "limit": preferences.rc_limit,
                "hide_minor": preferences.rc_hide_minor,
                "hide_bots": preferences.rc_hide_bots,
                "hide_anons": preferences.rc_hide_anons,
                "hide_patrolled": preferences.rc_hide_patrolled,
                "hide_myself": preferences.rc_hide_myself,
            }
        ),
        "watchlist_form": PreferencesWatchlistForm(
            initial={
                "days": preferences.watchlist_days,
                "limit": preferences.watchlist_limit,
                "hide_minor": preferences.watchlist_hide_minor,
                "hide_bots": preferences.watchlist_hide_bots,
                "watch_on_edit": preferences.watch_on_edit,
                "watch_on_create": preferences.watch_on_create,
                "watchlist_email": preferences.watchlist_email,
            }
        ),
        "notifications_form": PreferencesNotificationsForm(
            initial={"in_app": get_notification_preference(preferences.user).in_app}
        ),
        "email_form": PreferencesEmailForm(
            initial={
                "email_allow": preferences.email_allow,
                "email_allow_new_users": preferences.email_allow_new_users,
            }
        ),
        "email_address_form": EmailAddressForm(initial={"email": preferences.user.email}),
        "password_form": ChangePasswordForm(),
    }


def _sessions_context(request: HttpRequest, user: WikiUser) -> dict[str, object]:
    """Build the device rows (without session keys) and recent auth events."""
    current_key = request.session.session_key
    rows = [
        {
            "id": row.pk,
            "device": row.device,
            "ip_address": row.ip_address,
            "created_at": row.created_at,
            "last_seen_at": row.last_seen_at,
            "is_current": row.session_key == current_key,
        }
        for row in list_active_sessions(user)
    ]
    events = AuthEvent.objects.filter(user=user).order_by("-created_at")[:20]
    return {"active_sessions": rows, "recent_auth_events": list(events)}


def _gadgets_context(user: WikiUser) -> dict[str, object]:
    """Build the gadget checklist and its current effective selection.

    The initial value is the effective set, so a reader who has never saved the
    section sees default gadgets checked and can uncheck them.
    """
    available = gadget_choices()
    selected = selected_gadget_names(user)
    return {
        "gadget_choices": available,
        "gadgets_form": PreferencesGadgetsForm(
            initial={"gadgets": sorted(selected)},
            available=available,
        ),
    }


def _tokens_context(user: WikiUser) -> dict[str, object]:
    """Build token and bot-credential rows without secrets or hashes."""
    tokens = [
        {
            "id": token.pk,
            "label": token.label,
            "created_at": token.created_at,
            "expires_at": token.expires_at,
            "last_used_at": token.last_used_at,
            "is_active": token.is_active,
            "status": token.status,
        }
        for token in ApiToken.objects.filter(user=user)
        .select_related("user")
        .order_by("-created_at")
    ]
    credentials = [
        {
            "credential_id": credential.credential_id,
            "name": credential.name,
            "created_at": credential.created_at,
            "expires_at": credential.expires_at,
            "last_used_at": credential.last_used_at,
            "is_active": credential.is_active,
            "status": credential.status,
        }
        for credential in BotCredential.objects.filter(user=user).order_by("-created_at")
    ]
    return {
        "api_tokens": tokens,
        "bot_credentials": credentials,
        "api_token_form": ApiTokenCreateForm(),
        "token_day_choices": token_day_choices(),
        "bot_credential_form": BotCredentialCreateForm(),
        "issued_token": None,
        "issued_bot_secret": None,
        "can_create_bot": user.has_perm("user.bot"),
        "bot_create_action": "",
        "bot_revoke_action": "",
        "bot_create_hidden": {"section": "tokens", "action": "create_bot"},
        "bot_revoke_hidden": {"section": "tokens", "action": "revoke_bot"},
        "bot_manage_url": reverse("wiki-special-bot-passwords"),
    }


def _totp_qr_svg(user, pending_secret: str) -> str:
    """Return the enrollment QR SVG, or empty when not enrolling/too long."""
    if not pending_secret:
        return ""
    from apps.core.services.qrcode_svg import qr_svg

    try:
        return qr_svg(enrollment_uri(user, pending_secret))
    except ValueError:
        return ""


def _security_context(user: WikiUser) -> dict[str, object]:
    """Build the two-factor status, enrollment material and action forms."""
    totp = UserTOTP.objects.filter(user=user).first()
    confirmed = bool(totp is not None and totp.confirmed_at is not None)
    pending = bool(totp is not None and totp.confirmed_at is None)
    pending_secret = totp.secret if totp is not None and pending else ""
    return {
        "totp": totp,
        "totp_enabled": confirmed,
        "totp_enrollment_pending": pending,
        "totp_secret": pending_secret,
        "totp_provisioning_uri": (enrollment_uri(user, pending_secret) if pending_secret else ""),
        "totp_qr_svg": _totp_qr_svg(user, pending_secret),
        "totp_recovery_codes_remaining": (
            len(totp.recovery_code_hashes or []) if confirmed and totp is not None else 0
        ),
        "totp_recovery_codes": None,
        "totp_code_form": TOTPCodeForm(),
        "totp_disable_form": TOTPDisableForm(),
        "totp_regenerate_form": TOTPRegenerateForm(),
    }


def _render_preferences(request: HttpRequest, context: dict) -> HttpResponse:
    """Render the preferences page, forbidding caching when a secret is shown.

    API-token, bot-password, TOTP-secret and recovery-code values are displayed
    on a direct POST response, so that response must never be stored by a shared
    cache or the browser's back/forward cache.
    """
    response = render(request, "webui/preferences.html", context)
    if (
        context.get("issued_token")
        or context.get("issued_bot_secret")
        or context.get("issued_feed_url")
        or context.get("totp_secret")
        or context.get("totp_recovery_codes")
    ):
        response["Cache-Control"] = "no-store"
    return response


def _revoke_all_bot_credentials(user: WikiUser) -> None:
    """Revoke every bot credential when the user chooses a full credential purge."""
    from apps.user.models import BotCredential
    from apps.user.services.audit import EVENT_BOT_CREDENTIAL_REVOKED, record_auth_event

    updated = BotCredential.objects.filter(user=user, revoked_at__isnull=True).update(
        revoked_at=timezone.now()
    )
    if updated:
        record_auth_event(
            event=EVENT_BOT_CREDENTIAL_REVOKED,
            user=user,
            identifier=user.get_username(),
            details={"count": updated, "reason": "user_requested"},
        )


def preferences_view(request: HttpRequest) -> HttpResponse:
    """Render and save the signed-in user's preferences."""
    if not request.user.is_authenticated:
        return _login_redirect(request)
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    section = request.POST.get("section") or request.GET.get("section") or "profile"
    if section not in PREFERENCES_SECTIONS:
        section = "profile"
    user = request.user
    preferences = get_preferences(user)
    context = _profile_forms(preferences)
    context.update(
        {
            "section": section,
            "sections": PREFERENCES_SECTIONS,
            "preferences": preferences,
            "rights": user_rights_state(user),
            "email_available": email_available(),
            "confirmation_pending": bool(user.email and user.email_confirmed_at is None),
            "feed_enabled": bool(preferences.watchlist_feed_token_hash),
        }
    )
    if section == "sessions":
        context.update(_sessions_context(request, user))
    if section == "tokens":
        context.update(_tokens_context(user))
    if section == "security":
        context.update(_security_context(user))
    if section == "gadgets":
        context.update(_gadgets_context(user))

    if request.method == "POST" and section == "tokens":
        return _handle_tokens_post(request, user, context)
    if request.method == "POST" and section == "security":
        return _handle_security_post(request, user, context)

    if request.method == "POST" and section == "watchlist":
        action = request.POST.get("action")
        if action in {"generate_feed", "revoke_feed"}:
            return _handle_watchlist_feed_post(request, user, context)

    if request.method == "POST":
        form = _handle_preferences_post(request, section, user, preferences)
        if isinstance(form, HttpResponse):
            return form
        if section == "email":
            key = "email_address_form" if request.POST.get("action") == "address" else "email_form"
        else:
            key = f"{section.replace('-', '_')}_form"
        context[key] = form
        if not form.is_valid():
            context["section"] = section

    return _render_preferences(request, context)


def _handle_watchlist_feed_post(
    request: HttpRequest,
    user: WikiUser,
    context: dict,
) -> HttpResponse:
    """Generate or revoke the private watchlist feed token.

    A new URL is rendered exactly once with ``Cache-Control: no-store``; the
    database keeps only its digest, so it cannot be shown again.
    """
    if request.POST.get("action") == "revoke_feed":
        revoke_watchlist_feed_token(user=user)
        context["feed_enabled"] = False
        messages.success(request, _("Your watchlist feed was revoked."))
        return redirect(f"{reverse('wiki-preferences')}?section=watchlist")

    token = issue_watchlist_feed_token(user=user)
    context["feed_enabled"] = True
    context["issued_feed_url"] = _absolute(request, "wiki-watchlist-feed", token=token)
    messages.success(request, _("Your watchlist feed URL was created."))
    return _render_preferences(request, context)


def _handle_tokens_post(request: HttpRequest, user: WikiUser, context: dict) -> HttpResponse:
    """Handle token and bot-password actions, rendering secrets exactly once."""
    action = request.POST.get("action")

    if action == "create_token":
        token_form = ApiTokenCreateForm(request.POST)
        if token_form.is_valid():
            _token, key = create_api_token(
                user=user,
                label=token_form.cleaned_data["label"],
                days=int(token_form.cleaned_data["days"]),
                actor=user,
            )
            context.update(_tokens_context(user))
            context["issued_token"] = key
            messages.success(request, _("Your API token was created."))
            return _render_preferences(request, context)
        context["api_token_form"] = token_form
        return _render_preferences(request, context)

    if action == "revoke_token":
        raw_id = request.POST.get("token_id") or ""
        if raw_id.isdigit():
            token = get_object_or_404(ApiToken, pk=int(raw_id), user=user)
            revoke_api_token(token, actor=user, reason="user_requested")
            messages.success(request, _("That API token was revoked."))
        return redirect(f"{reverse('wiki-preferences')}?section=tokens")

    if action == "rotate_token":
        raw_id = request.POST.get("token_id") or ""
        if raw_id.isdigit():
            token = get_object_or_404(ApiToken, pk=int(raw_id), user=user)
            try:
                raw_days = (request.POST.get("rotate_days") or "").strip()
                _replacement, key = rotate_api_token(
                    token, days=int(raw_days) if raw_days.isdigit() else None, actor=user
                )
            except ContentValidationError as exc:
                messages.error(request, exc.message)
                return redirect(f"{reverse('wiki-preferences')}?section=tokens")
            context.update(_tokens_context(user))
            context["issued_token"] = key
            messages.success(request, _("That API token was rotated."))
            return _render_preferences(request, context)
        return redirect(f"{reverse('wiki-preferences')}?section=tokens")

    if action == "create_bot":
        bot_form = BotCredentialCreateForm(request.POST)
        if bot_form.is_valid():
            try:
                _credential, secret = create_bot_credential(
                    user=user,
                    actor=user,
                    name=bot_form.cleaned_data["name"],
                    expires_at=_bot_expiry(bot_form.cleaned_data["days"]),
                )
            except ContentValidationError as exc:
                bot_form.add_error(None, exc.message)
            else:
                context.update(_tokens_context(user))
                context["issued_bot_secret"] = secret
                messages.success(request, _("Your bot password was created."))
                return _render_preferences(request, context)
        context["bot_credential_form"] = bot_form
        return _render_preferences(request, context)

    if action == "revoke_bot":
        raw_id = request.POST.get("credential_id") or ""
        try:
            credential_id = uuid.UUID(raw_id)
        except ValueError:
            raise Http404 from None
        get_object_or_404(BotCredential, credential_id=credential_id, user=user)
        revoke_bot_credential(credential_id=credential_id, actor=user)
        messages.success(request, _("That bot password was revoked."))
        return redirect(f"{reverse('wiki-preferences')}?section=tokens")

    return redirect(f"{reverse('wiki-preferences')}?section=tokens")


def _handle_security_post(request: HttpRequest, user: WikiUser, context: dict) -> HttpResponse:
    """Handle one two-factor action, rendering secrets only on the direct response.

    ``start`` shows the secret and provisioning URI, ``confirm`` shows the new
    recovery codes once, and ``disable``/``regenerate`` re-check the current
    password. Every response that carries a secret is rendered with
    ``Cache-Control: no-store`` by :func:`_render_preferences`.
    """
    action = request.POST.get("action")

    if action == "start":
        try:
            start_enrollment(user)
        except TOTPAlreadyEnabled:
            messages.error(request, "Two-factor authentication is already enabled.")
            return redirect(f"{reverse('wiki-preferences')}?section=security")
        context.update(_security_context(user))
        messages.success(
            request,
            "Add the secret to your authenticator app, then enter a code to finish.",
        )
        return _render_preferences(request, context)

    if action == "confirm":
        code_form = TOTPCodeForm(request.POST)
        if code_form.is_valid():
            try:
                codes = confirm_enrollment(user, code_form.cleaned_data["code"])
            except (TOTPNotStarted, TOTPAlreadyEnabled, InvalidTOTPCode) as exc:
                code_form.add_error(None, exc.message)
            else:
                context.update(_security_context(user))
                context["totp_recovery_codes"] = codes
                messages.success(
                    request,
                    "Two-factor authentication is enabled. Store the recovery codes now.",
                )
                return _render_preferences(request, context)
        context["totp_code_form"] = code_form
        return _render_preferences(request, context)

    if action == "disable":
        disable_form = TOTPDisableForm(request.POST)
        if disable_form.is_valid():
            try:
                disable_totp(
                    user,
                    password=disable_form.cleaned_data["password"],
                    code=disable_form.cleaned_data["code"],
                )
            except InvalidTOTPPassword as exc:
                disable_form.add_error("password", exc.message)
            except (InvalidTOTPCode, TOTPNotEnabled) as exc:
                disable_form.add_error("code", exc.message)
            else:
                messages.success(request, "Two-factor authentication was disabled.")
                return redirect(f"{reverse('wiki-preferences')}?section=security")
        context["totp_disable_form"] = disable_form
        return _render_preferences(request, context)

    if action == "regenerate":
        regenerate_form = TOTPRegenerateForm(request.POST)
        if regenerate_form.is_valid():
            try:
                codes = regenerate_recovery_codes(
                    user,
                    password=regenerate_form.cleaned_data["password"],
                    code=regenerate_form.cleaned_data["code"],
                )
            except InvalidTOTPPassword as exc:
                regenerate_form.add_error("password", exc.message)
            except (InvalidTOTPCode, TOTPNotEnabled) as exc:
                regenerate_form.add_error("code", exc.message)
            else:
                context.update(_security_context(user))
                context["totp_recovery_codes"] = codes
                messages.success(
                    request,
                    "New recovery codes were generated. The previous codes no longer work.",
                )
                return _render_preferences(request, context)
        context["totp_regenerate_form"] = regenerate_form
        return _render_preferences(request, context)

    return redirect(f"{reverse('wiki-preferences')}?section=security")


def _bot_expiry(days: str):
    """Return the bot-credential expiry for a form value; ``0`` never expires."""
    value = int(days)
    return timezone.now() + timedelta(days=value) if value > 0 else None


def bot_passwords_view(request: HttpRequest) -> HttpResponse:
    """Create, list and revoke the signed-in user's bot passwords.

    The page is owner-scoped: there is no target parameter. Creating a credential
    needs ``user.bot``; listing and revocation stay available after that right is
    removed, so the owner can always clean up old automation credentials. The
    generated secret is rendered on the direct POST response with
    ``Cache-Control: no-store`` and is never stored in the session or a message.
    """
    if not request.user.is_authenticated:
        return _login_redirect(request)
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    user = request.user
    can_create = user.has_perm("user.bot")
    form = BotCredentialCreateForm()
    issued_secret: str | None = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create":
            if not can_create:
                return HttpResponseForbidden(_("You may not create bot passwords."))
            form = BotCredentialCreateForm(request.POST)
            if form.is_valid():
                try:
                    _credential, issued_secret = create_bot_credential(
                        user=user,
                        actor=user,
                        name=form.cleaned_data["name"],
                        expires_at=_bot_expiry(form.cleaned_data["days"]),
                    )
                except ContentValidationError as exc:
                    form.add_error(None, exc.message)
        elif action == "revoke":
            raw_id = request.POST.get("credential_id") or ""
            try:
                credential_id = uuid.UUID(raw_id)
            except ValueError:
                raise Http404 from None
            get_object_or_404(BotCredential, credential_id=credential_id, user=user)
            revoke_bot_credential(credential_id=credential_id, actor=user)
            messages.success(request, _("That bot password was revoked."))
            return redirect(reverse("wiki-special-bot-passwords"))
        else:
            return HttpResponseBadRequest(_("Unknown action."))

    context: dict[str, Any] = {
        "bot_credentials": list(list_bot_credentials(user)),
        "bot_credential_form": form,
        "issued_bot_secret": issued_secret,
        "can_create_bot": can_create,
        "bot_create_action": "",
        "bot_revoke_action": "",
        "bot_create_hidden": {"action": "create"},
        "bot_revoke_hidden": {"action": "revoke"},
        "bot_manage_url": "",
    }
    response = render(request, "webui/special/bot_passwords.html", context)
    if issued_secret is not None:
        response["Cache-Control"] = "no-store"
    return response


def _handle_preferences_post(request, section, user, preferences) -> Any:
    """Dispatch one preference-section save.

    Returns either an ``HttpResponse`` (success/redirect) or the bound form with
    errors for re-rendering.
    """
    form: Any
    if section == "sessions":
        action = request.POST.get("action")
        if action == "revoke":
            raw_id = request.POST.get("session_id") or ""
            if not raw_id.isdigit():
                raise Http404
            row = get_object_or_404(UserSession, pk=int(raw_id), user=user)
            revoke_session(row, actor=user, reason="user_requested", request=request)
            messages.success(request, _("That device was signed out."))
        elif action == "revoke_others":
            revoke_all_sessions(
                user,
                except_key=request.session.session_key,
                actor=user,
                reason="user_requested",
            )
            if request.POST.get("also_tokens"):
                revoke_all_api_tokens(user, reason="user_requested")
                _revoke_all_bot_credentials(user)
            messages.success(request, _("Other devices were signed out."))
        return redirect(f"{reverse('wiki-preferences')}?section=sessions")

    if section == "gadgets":
        form = PreferencesGadgetsForm(
            request.POST,
            available=gadget_choices(),
        )
        if form.is_valid():
            update_preferences(user, gadgets=form.cleaned_data["gadgets"])
            messages.success(request, _("Saved"))
            return redirect(f"{reverse('wiki-preferences')}?section=gadgets")
        return form

    if section == "profile":
        form = PreferencesProfileForm(request.POST)
        if form.is_valid():
            user.real_name = form.cleaned_data["real_name"].strip()
            user.save(update_fields=["real_name"])
            try:
                update_preferences(
                    user,
                    signature=form.cleaned_data["signature"],
                    language=form.cleaned_data["language"],
                    text_direction=form.cleaned_data["text_direction"],
                    timezone=form.cleaned_data["timezone"],
                )
            except InvalidPreferences as exc:
                form.add_error(None, exc.message)
                return form
            _apply_session_preferences(request, get_preferences(user))
            messages.success(request, _("Your profile was saved."))
            return redirect(f"{reverse('wiki-preferences')}?section=profile")
        return form

    if section == "recent-changes":
        form = PreferencesRecentChangesForm(request.POST)
        if form.is_valid():
            update_preferences(
                user,
                rc_days=form.cleaned_data["days"],
                rc_limit=form.cleaned_data["limit"],
                rc_hide_minor=form.cleaned_data["hide_minor"],
                rc_hide_bots=form.cleaned_data["hide_bots"],
                rc_hide_anons=form.cleaned_data["hide_anons"],
                rc_hide_patrolled=form.cleaned_data["hide_patrolled"],
                rc_hide_myself=form.cleaned_data["hide_myself"],
            )
            messages.success(request, _("Your recent-changes defaults were saved."))
            return redirect(f"{reverse('wiki-preferences')}?section=recent-changes")
        return form

    if section == "watchlist":
        form = PreferencesWatchlistForm(request.POST)
        if form.is_valid():
            update_preferences(
                user,
                watchlist_days=form.cleaned_data["days"],
                watchlist_limit=form.cleaned_data["limit"],
                watchlist_hide_minor=form.cleaned_data["hide_minor"],
                watchlist_hide_bots=form.cleaned_data["hide_bots"],
                watch_on_edit=form.cleaned_data["watch_on_edit"],
                watch_on_create=form.cleaned_data["watch_on_create"],
                watchlist_email=form.cleaned_data["watchlist_email"],
            )
            messages.success(request, _("Your watchlist defaults were saved."))
            return redirect(f"{reverse('wiki-preferences')}?section=watchlist")
        return form

    if section == "notifications":
        form = PreferencesNotificationsForm(request.POST)
        if form.is_valid():
            update_notification_preference(
                user,
                in_app=form.cleaned_data["in_app"],
            )
            messages.success(request, gettext("Your notification settings were saved."))
            return redirect(f"{reverse('wiki-preferences')}?section=notifications")
        return form

    if section == "email":
        if request.POST.get("action") == "address":
            form = EmailAddressForm(request.POST)
            if form.is_valid():
                return _save_email_address(request, user, form)
            return form
        form = PreferencesEmailForm(request.POST)
        if form.is_valid():
            update_preferences(
                user,
                email_allow=form.cleaned_data["email_allow"],
                email_allow_new_users=form.cleaned_data["email_allow_new_users"],
            )
            messages.success(request, _("Your email options were saved."))
            return redirect(f"{reverse('wiki-preferences')}?section=email")
        return form

    form = ChangePasswordForm(request.POST)
    if form.is_valid():
        if not user.check_password(form.cleaned_data["current_password"]):
            form.add_error("current_password", _("That is not your current password."))
            return form
        user.set_password(form.cleaned_data["new_password"])
        user.save(update_fields=["password"])
        on_password_changed(request, user)
        messages.success(request, _("Your password was changed."))
        return redirect(f"{reverse('wiki-preferences')}?section=password")
    return form


def _save_email_address(request, user, form: EmailAddressForm):
    """Start an email-address change, or remove the address when cleared."""
    address = (form.cleaned_data["email"] or "").strip()
    if not address:
        user.email = ""
        user.email_confirmed_at = None
        user.save(update_fields=["email", "email_confirmed_at"])
        messages.success(request, _("Your email address was removed."))
        return redirect(f"{reverse('wiki-preferences')}?section=email")

    if address.casefold() == (user.email or "").casefold() and user.email_confirmed_at:
        messages.info(request, _("That address is already confirmed."))
        return redirect(f"{reverse('wiki-preferences')}?section=email")
    if not email_available():
        form.add_error(None, _("Email is not enabled on this wiki."))
        return form
    try:
        send_email_confirmation(
            user=user,
            new_email=address,
            confirm_url=_absolute(request, "wiki-confirm-email", token="TOKEN").removesuffix(
                "TOKEN"
            ),
        )
    except EmailUnavailable as exc:
        form.add_error(None, exc.message)
        return form
    messages.success(
        request,
        _("A confirmation link was sent. Your address changes when you open it."),
    )
    return redirect(f"{reverse('wiki-preferences')}?section=email")


def password_reset_request_view(request: HttpRequest) -> HttpResponse:
    """Send a password-reset link without revealing whether an account exists."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    captcha_required = captcha_enabled()
    form = PasswordResetRequestForm(request.POST or None, captcha_required=captcha_required)
    if (
        request.method == "POST"
        and form.is_valid()
        and validate_captcha_form(request, form, required=captcha_required)
    ):
        identifier = form.cleaned_data["identifier"].strip()
        users = list(WikiUser.objects.filter(username__iexact=identifier, is_deleted=False))
        if not users:
            users = list(WikiUser.objects.filter(email__iexact=identifier, is_deleted=False))
        ip = client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "")
        if is_password_reset_throttled(identifier):
            record_auth_event(
                event=EVENT_PASSWORD_RESET_THROTTLED,
                user=users[0] if users else None,
                identifier=identifier,
                ip_address=ip,
                user_agent=user_agent,
            )
            return render(request, "webui/password_reset_done.html")
        record_auth_event(
            event=EVENT_PASSWORD_RESET_REQUESTED,
            user=users[0] if users else None,
            identifier=identifier,
            ip_address=ip,
            user_agent=user_agent,
        )
        for user in users:
            if not user.is_active or not user.email:
                continue
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            try:
                send_password_reset(
                    user=user,
                    reset_url=_absolute(
                        request,
                        "wiki-password-reset-confirm",
                        uidb64=uid,
                        token=token,
                    ),
                )
            except EmailUnavailable:
                pass
        return render(request, "webui/password_reset_done.html")
    return render(
        request,
        "webui/password_reset.html",
        {
            "form": form,
            "captcha_question": captcha_question(request, required=captcha_required),
        },
    )


def password_reset_confirm_view(request: HttpRequest, uidb64: str, token: str) -> HttpResponse:
    """Validate a reset link and set a new password."""
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    user = _user_from_uid(uidb64)
    valid = user is not None and default_token_generator.check_token(user, token)
    if not valid:
        return render(
            request,
            "webui/password_reset_confirm.html",
            {"valid": False},
            status=400,
        )

    form = SetPasswordForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        assert user is not None
        user.set_password(form.cleaned_data["new_password"])
        user.save(update_fields=["password"])
        revoke_all_sessions(user, actor=user, reason="password_reset")
        revoke_all_api_tokens(user, reason="password_reset")
        messages.success(request, _("Your password was changed. You can sign in now."))
        return redirect(reverse("wiki-login"))
    return render(
        request,
        "webui/password_reset_confirm.html",
        {"valid": True, "form": form},
    )


def _user_from_uid(uidb64: str) -> WikiUser | None:
    """Decode a uidb64 value into an active, non-deleted user."""
    try:
        user_id = force_str(urlsafe_base64_decode(uidb64))
        user = WikiUser.objects.get(pk=user_id)
    except (TypeError, ValueError, OverflowError, WikiUser.DoesNotExist):
        return None
    if user.is_deleted or not user.is_active:
        return None
    return user


def confirm_email_view(request: HttpRequest, token: str) -> HttpResponse:
    """Consume an email-confirmation token and report the result."""
    try:
        user = confirm_email(token)
    except InvalidEmailToken:
        return render(request, "webui/email_confirm.html", {"confirmed": False}, status=400)
    if request.user.is_authenticated and request.user.pk == user.pk:
        messages.success(request, _("Your email address is confirmed."))
        return redirect(f"{reverse('wiki-preferences')}?section=email")
    messages.success(request, _("This email address is confirmed. Sign in to continue."))
    return redirect(reverse("wiki-login"))


def email_user_view(request: HttpRequest, username: str) -> HttpResponse:
    """Send one wiki-mediated email to another account."""
    if not request.user.is_authenticated:
        return _login_redirect(request)
    target = WikiUser.objects.filter(username__iexact=username, is_deleted=False).first()
    if target is None:
        raise Http404
    if not can(request.user, "send_email"):
        return HttpResponseForbidden(_("You may not send email."))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    form = EmailUserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            send_user_email(
                sender=request.user,
                target=target,
                subject=form.cleaned_data["subject"],
                body=form.cleaned_data["body"],
            )
        except EmailUnavailable as exc:
            form.add_error(None, exc.message)
        else:
            messages.success(request, _("Your message was sent."))
            return redirect(reverse("wiki-contributions", kwargs={"username": target.username}))

    return render(
        request,
        "webui/email_user.html",
        {"form": form, "target": target, "email_available": email_available()},
    )


def _page_url(page) -> str | None:
    """Return the canonical page URL, or ``None`` when the page has no title."""
    title = page.primary_title
    if not title:
        return None
    name = namespace_name(page.namespace)
    full = f"{name}:{title}" if name else title
    return reverse("wiki-page", kwargs={"title": full})


def _resolve_contributor(identifier: str):
    """Return ``(user, author_ip)`` for a username or IP address, or ``(None, None)``."""
    user = WikiUser.objects.filter(username__iexact=identifier).first()
    if user is not None:
        return user, None
    try:
        address = str(ipaddress.ip_address(identifier))
    except ValueError:
        return None, None
    if Revision.objects.filter(author__isnull=True, author_ip=address).exists():
        return None, address
    return None, None


def _flag_param(request: HttpRequest, name: str) -> bool:
    """Read a MediaWiki-style boolean flag (``0``/``false`` turns it off)."""
    if name not in request.GET:
        return False
    return request.GET.get(name, "").strip().lower() not in {"0", "false", "no", "off", ""}


def contributions_view(request: HttpRequest, username: str) -> HttpResponse:
    """Render a user profile and their visible revisions.

    The listing accepts ``namespace``, ``tag``, ``hideminor``, ``top`` (current
    revision of each page), ``deleted`` (deleted contributions for reviewers),
    ``month``/``year`` and ``start``/``end``. Malformed date filters are
    ignored so a bad bookmark still renders the profile.
    """
    target_user, author_ip = _resolve_contributor(username)
    if target_user is None and author_ip is None:
        raise Http404

    namespace = request.GET.get("namespace", "")
    namespace_filter = int(namespace) if namespace.isdigit() else None
    if namespace_filter is not None and not is_known_namespace(namespace_filter):
        namespace_filter = None

    raw_start = request.GET.get("start", "")
    raw_end = request.GET.get("end", "")
    raw_year = request.GET.get("year", "")
    raw_month = request.GET.get("month", "")
    try:
        start, end = resolve_contribution_bounds(
            year=raw_year,
            month=raw_month,
            start=raw_start,
            end=raw_end,
        )
    except ValueError:
        start = end = None

    deleted_allowed = can_view_deleted(request.user)
    filters = ContributionFilters(
        namespace=namespace_filter,
        tag=(request.GET.get("tag") or "").strip(),
        hide_minor=_flag_param(request, "hideminor"),
        top_only=_flag_param(request, "top"),
        deleted=_flag_param(request, "deleted") and deleted_allowed,
        start=start,
        end=end,
    )
    revisions = contributions_queryset(
        viewer=request.user,
        author=target_user,
        author_ip=author_ip,
        filters=filters,
    ).prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
    revisions = revisions.order_by("-created_at", "-pk")

    page_obj = Paginator(revisions, 50).get_page(request.GET.get("page"))
    # Deleting a page releases its active binding, so a deleted-contribution row
    # has no current title. Resolve the newest historical binding once for the
    # whole page instead of issuing a title query per row.
    missing_title_ids = {
        revision.page_id for revision in page_obj if not revision.page.primary_title
    }
    historical_titles: dict[int, str] = {}
    if missing_title_ids:
        bindings = (
            TitleBinding.objects.filter(page_id__in=missing_title_ids)
            .order_by("page_id", "-id")
            .values_list("page_id", "display_title")
        )
        for page_id, display_title in bindings:
            historical_titles.setdefault(page_id, display_title)
    rows = [
        {
            "revision": revision,
            "page_title": (
                revision.page.primary_title
                or historical_titles.get(revision.page_id)
                or f"Page {revision.page_id}"
            ),
            "page_url": _page_url(revision.page),
            "diff_url": reverse("wiki-page", kwargs={"title": _title_for_diff(revision.page)})
            + f"?diff=prev&oldid={revision.pk}",
        }
        for revision in page_obj
    ]

    profile = None
    if target_user is not None:
        edit_count = Revision.objects.filter(author=target_user, deleted=False).count()
        preferences = UserPreferences.objects.filter(user=target_user).first()
        profile = {
            "user": target_user,
            "groups": list(target_user.groups.order_by("name").values_list("name", flat=True)),
            "edit_count": edit_count,
            "blocked": target_user.is_currently_blocked,
            "joined": target_user.date_joined,
            "email_allowed": bool(
                target_user.email
                and (preferences is None or preferences.email_allow)
                and request.user.is_authenticated
                and can(request.user, "send_email")
            ),
        }

    return render(
        request,
        "webui/contributions.html",
        {
            "identifier": target_user.username if target_user is not None else author_ip,
            "profile": profile,
            "rows": rows,
            "page_obj": page_obj,
            "namespace": namespace_filter,
            "namespaces": namespaces_info(),
            "can_block": can(request.user, "block"),
            "can_patrol": can(request.user, "patrol"),
            "can_view_deleted": deleted_allowed,
            "filters": {
                "month": raw_month,
                "year": raw_year,
                "start": raw_start,
                "end": raw_end,
                "tag": filters.tag,
                "hide_minor": filters.hide_minor,
                "top": filters.top_only,
                "deleted": filters.deleted,
            },
        },
    )


def _title_for_diff(page) -> str:
    """Return the URL title used to link a page's diff."""
    title = page.primary_title or f"Page {page.pk}"
    name = namespace_name(page.namespace)
    return f"{name}:{title}" if name else title


@require_GET
def user_page_view(request: HttpRequest, username: str) -> HttpResponse:
    """Redirect ``/user/<name>`` to the canonical ``User:`` page."""
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": f"User:{username}"}))


@require_GET
def user_talk_view(request: HttpRequest, username: str) -> HttpResponse:
    """Redirect ``/user/<name>/talk`` to the canonical ``User talk:`` page."""
    return HttpResponseRedirect(reverse("wiki-page", kwargs={"title": f"User_talk:{username}"}))
