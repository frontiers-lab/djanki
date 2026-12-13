"""Browser sign-in, sign-out and self-service account creation."""

from __future__ import annotations

from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from apps.interface.services.messages import ui as _

from apps.core.exceptions import RateLimited
from apps.core.models import SiteConfig
from apps.user.exceptions import InvalidRegistration
from apps.user.middleware import client_ip
from apps.user.services.accounts import MIN_PASSWORD_LENGTH, register_user
from apps.user.services.audit import (
    EVENT_LOGIN_FAILED,
    EVENT_LOGIN_THROTTLED,
    is_login_throttled,
    record_auth_event,
)
from apps.user.services.sessions import begin_session, end_session
from apps.webui.captcha import captcha_enabled, captcha_question, validate_captcha_form
from apps.webui.forms import LoginForm, RegisterForm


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


def login_view(request: HttpRequest) -> HttpResponse:
    """Render the sign-in form and start a session for valid credentials."""
    if request.user.is_authenticated:
        return HttpResponseRedirect(reverse("wiki-home"))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])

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
        else:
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
            register_user(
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
            authenticated = authenticate(
                request,
                username=form.cleaned_data["username"],
                password=form.cleaned_data["password"],
            )
            if authenticated is not None:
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
