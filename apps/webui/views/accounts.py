"""Browser sign-in, sign-out and self-service account creation."""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from apps.interface.services.messages import ui as _

from apps.core.exceptions import RateLimited
from apps.core.models import SiteConfig
from apps.user.exceptions import InvalidRegistration
from apps.user.middleware import client_ip
from apps.user.models import WikiUser
from apps.user.services.accounts import MIN_PASSWORD_LENGTH, register_user
from apps.user.services.audit import (
    EVENT_LOGIN_FAILED,
    EVENT_LOGIN_THROTTLED,
    is_login_throttled,
    record_auth_event,
)
from apps.user.exceptions import EmailUnavailable
from apps.user.services.email import email_available, send_email_confirmation
from apps.user.services.sessions import begin_session, end_session
from apps.user.services.totp import has_confirmed_totp, verify_second_factor
from apps.webui.captcha import captcha_enabled, captcha_question, validate_captcha_form
from apps.webui.forms import LoginForm, RegisterForm, TOTPCodeForm

_TOTP_PENDING_KEY = "_totp_pending"
"""Session key holding the short-lived state between password and code entry."""

_TOTP_PENDING_TTL = timedelta(minutes=5)
"""How long a password-verified browser may take to enter its second factor."""

_TOTP_MAX_ATTEMPTS = 5
"""Wrong codes allowed in one pending step before the browser must sign in again."""


def _safe_next(request: HttpRequest) -> str:
    """Return the requested post-login destination when it stays on this host."""
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return target
    return ""


def _redirect_after_auth(request: HttpRequest) -> HttpResponse:
    """Send the reader back where they came from, or to the home page."""
    target = _safe_next(request)
    return HttpResponseRedirect(target or reverse("wiki-home"))


def _sessions_url(request: HttpRequest) -> str:
    """Return the absolute active-sessions preferences URL for notification links."""
    path = reverse("wiki-preferences")
    return f"{request.build_absolute_uri(path)}?section=sessions"


def _password_fingerprint(user: WikiUser) -> str:
    """Return a keyed digest that invalidates pending 2FA after a password change."""
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        f"totp-pending:{user.pk}:{user.password}".encode("utf-8"),
        hashlib.sha256,
    )
    return digest.hexdigest()


def _clear_pending_totp(request: HttpRequest) -> None:
    """Remove any password-verified second-factor state from the session."""
    if _TOTP_PENDING_KEY in request.session:
        request.session.pop(_TOTP_PENDING_KEY, None)
        request.session.modified = True


def _pending_totp(request: HttpRequest) -> tuple[dict, WikiUser] | None:
    """Return valid pending sign-in state and its user, or clear and return ``None``.

    The pending state is valid for five minutes, only for an active account whose
    password hash has not changed and whose TOTP factor is still confirmed. Any
    failed check discards it, so a stale browser cannot skip the second step.
    """
    data = request.session.get(_TOTP_PENDING_KEY)
    if not isinstance(data, dict):
        return None
    try:
        issued = datetime.fromisoformat(str(data.get("issued_at", "")))
    except ValueError:
        _clear_pending_totp(request)
        return None
    if issued + _TOTP_PENDING_TTL <= timezone.now():
        _clear_pending_totp(request)
        return None

    user_id = data.get("user_id")
    if not isinstance(user_id, int):
        _clear_pending_totp(request)
        return None
    user = WikiUser.objects.filter(pk=user_id, is_active=True, is_deleted=False).first()
    if user is None or not has_confirmed_totp(user):
        _clear_pending_totp(request)
        return None
    fingerprint = data.get("password_fingerprint")
    if not isinstance(fingerprint, str) or not hmac.compare_digest(
        fingerprint, _password_fingerprint(user)
    ):
        _clear_pending_totp(request)
        return None
    return data, user


def _store_pending_totp(
    request: HttpRequest,
    user: WikiUser,
    *,
    remember: bool,
    next_url: str,
    backend: str,
) -> None:
    """Remember that the password matched while the browser enters its second factor.

    No authentication happens here: the session carries only the account id,
    chosen login tier, safe next target, backend name, issue time, attempt count
    and a keyed password fingerprint. It never carries the password or the TOTP
    secret.
    """
    request.session[_TOTP_PENDING_KEY] = {
        "user_id": user.pk,
        "remember": bool(remember),
        "next": next_url,
        "backend": backend,
        "issued_at": timezone.now().isoformat(),
        "attempts": 0,
        "password_fingerprint": _password_fingerprint(user),
    }
    request.session.modified = True


def _render_totp_step(request: HttpRequest, form: TOTPCodeForm) -> HttpResponse:
    """Render the second sign-in step without authenticating the browser."""
    return render(
        request,
        "webui/login.html",
        {"form": form, "totp_required": True, "next": ""},
    )


def _complete_totp_login(request: HttpRequest) -> HttpResponse:
    """Verify the second factor and only then create the authenticated session.

    Wrong codes are recorded as ``auth.login_failed`` rows with ``stage: totp``,
    so the existing per-identifier failure limit throttles them exactly like
    wrong passwords. The response never distinguishes a wrong code from a
    disappeared or expired pending step beyond the generic retry message.
    """
    pending_result = _pending_totp(request)
    if pending_result is None:
        return render(
            request,
            "webui/login.html",
            {
                "form": LoginForm(),
                "next": "",
                "login_error": "That sign-in could not be completed. Sign in again.",
            },
        )
    pending, user = pending_result
    username = user.get_username()
    ip = client_ip(request)
    user_agent = request.META.get("HTTP_USER_AGENT", "")

    if is_login_throttled(username):
        record_auth_event(
            event=EVENT_LOGIN_THROTTLED,
            user=user,
            identifier=username,
            username=username,
            ip_address=ip,
            user_agent=user_agent,
            details={"stage": "totp"},
        )
        code_form = TOTPCodeForm(request.POST)
        code_form.add_error(None, _("Too many failed sign-in attempts. Try again later."))
        return _render_totp_step(request, code_form)

    code_form = TOTPCodeForm(request.POST)
    if not code_form.is_valid():
        return _render_totp_step(request, code_form)
    code = code_form.cleaned_data["code"]
    if verify_second_factor(user, code):
        _clear_pending_totp(request)
        backend = pending.get("backend")
        if isinstance(backend, str) and backend in settings.AUTHENTICATION_BACKENDS:
            setattr(user, "backend", backend)
        login(request, user)
        begin_session(
            request,
            remember=bool(pending.get("remember")),
            notifications_url=_sessions_url(request),
        )
        target = pending.get("next")
        if isinstance(target, str) and target:
            return HttpResponseRedirect(target)
        return HttpResponseRedirect(reverse("wiki-home"))

    record_auth_event(
        event=EVENT_LOGIN_FAILED,
        user=user,
        identifier=username,
        username=username,
        ip_address=ip,
        user_agent=user_agent,
        details={"stage": "totp"},
    )
    attempts = int(pending.get("attempts", 0)) + 1
    if attempts >= _TOTP_MAX_ATTEMPTS:
        _clear_pending_totp(request)
        return render(
            request,
            "webui/login.html",
            {
                "form": LoginForm(),
                "next": "",
                "login_error": _("Too many failed sign-in attempts. Try again later."),
            },
        )
    pending["attempts"] = attempts
    request.session[_TOTP_PENDING_KEY] = pending
    request.session.modified = True
    code_form.add_error(
        None, "That code is not correct. Check your authenticator app and try again."
    )
    return _render_totp_step(request, code_form)


def login_view(request: HttpRequest) -> HttpResponse:
    """Render the sign-in form and start a session only after every factor passes.

    A correct password for an account with a confirmed TOTP factor stores a
    short-lived pending state and renders the code form; ``login()`` and
    ``begin_session()`` run only after the code check succeeds. ``?restart=1``
    abandons a pending step so another account can sign in.
    """
    if request.user.is_authenticated:
        return HttpResponseRedirect(reverse("wiki-home"))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    if request.method == "POST" and request.POST.get("step") == "totp":
        return _complete_totp_login(request)

    if request.method == "GET" and request.GET.get("restart"):
        _clear_pending_totp(request)
    if request.method == "GET" and _pending_totp(request) is not None:
        return _render_totp_step(request, TOTPCodeForm())

    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"]
        ip = client_ip(request)
        user_agent = request.META.get("HTTP_USER_AGENT", "")
        if is_login_throttled(username):
            record_auth_event(
                event=EVENT_LOGIN_THROTTLED,
                identifier=username,
                username=username,
                ip_address=ip,
                user_agent=user_agent,
            )
            form.add_error(None, _("Too many failed sign-in attempts. Try again later."))
            return render(
                request,
                "webui/login.html",
                {"form": form, "next": _safe_next(request)},
            )
        user = authenticate(
            request,
            username=username,
            password=form.cleaned_data["password"],
        )
        if user is None:
            record_auth_event(
                event=EVENT_LOGIN_FAILED,
                identifier=username,
                username=username,
                ip_address=ip,
                user_agent=user_agent,
            )
            form.add_error(None, _("That username and password do not match."))
        elif has_confirmed_totp(user):
            _store_pending_totp(
                request,
                user,
                remember=bool(form.cleaned_data.get("remember")),
                next_url=_safe_next(request),
                backend=getattr(user, "backend", "") or "",
            )
            return _render_totp_step(request, TOTPCodeForm())
        else:
            _clear_pending_totp(request)
            login(request, user)
            begin_session(
                request,
                remember=bool(form.cleaned_data.get("remember")),
                notifications_url=_sessions_url(request),
            )
            return _redirect_after_auth(request)

    return render(
        request,
        "webui/login.html",
        {"form": form, "next": _safe_next(request)},
    )


def logout_view(request: HttpRequest) -> HttpResponse:
    """End the session. POST only, so a link cannot sign a reader out."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    end_session(request, reason="logout")
    logout(request)
    return HttpResponseRedirect(reverse("wiki-home"))


def register_view(request: HttpRequest) -> HttpResponse:
    """Create an account and sign it in when the site allows it."""
    if request.user.is_authenticated:
        return HttpResponseRedirect(reverse("wiki-home"))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

    registration_open = SiteConfig.get_solo().open_registration
    captcha_required = captcha_enabled() and registration_open
    form = RegisterForm(request.POST or None, captcha_required=captcha_required)

    if (
        request.method == "POST"
        and registration_open
        and form.is_valid()
        and validate_captcha_form(request, form, required=captcha_required)
    ):
        try:
            new_user = register_user(
                username=form.cleaned_data["username"],
                password=form.cleaned_data["password"],
                email=form.cleaned_data.get("email", ""),
                ip=client_ip(request),
            )
        except InvalidRegistration as exc:
            form.add_error(None, exc.message)
        except RateLimited as exc:
            form.add_error(None, exc.message)
        else:
            if new_user.email and email_available():
                try:
                    send_email_confirmation(
                        user=new_user,
                        new_email=new_user.email,
                        confirm_url=request.build_absolute_uri(
                            reverse("wiki-confirm-email", kwargs={"token": "TOKEN"})
                        ).removesuffix("TOKEN"),
                    )
                except EmailUnavailable:
                    pass
                else:
                    messages.info(
                        request,
                        _("A confirmation link was sent to your email address."),
                    )
            authenticated = authenticate(
                request,
                username=form.cleaned_data["username"],
                password=form.cleaned_data["password"],
            )
            if authenticated is not None:
                _clear_pending_totp(request)
                login(request, authenticated)
                begin_session(
                    request,
                    remember=False,
                    notifications_url=_sessions_url(request),
                )
            return HttpResponseRedirect(reverse("wiki-home"))

    return render(
        request,
        "webui/register.html",
        {
            "form": form,
            "registration_open": registration_open,
            "min_password_length": MIN_PASSWORD_LENGTH,
            "captcha_question": captcha_question(
                request, required=captcha_required and registration_open
            ),
        },
        status=400 if request.method == "POST" else 200,
    )
