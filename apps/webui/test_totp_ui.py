"""Browser tests for two-factor sign-in gating and preferences management."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.http import HttpResponse
from django.utils import timezone

from apps.user.models import AuthEvent, UserSession, UserTOTP
from apps.user.services.audit import EVENT_LOGIN_FAILED
from apps.user.services.totp import (
    STEP_SECONDS,
    confirm_enrollment,
    start_enrollment,
    totp_code,
    verify_recovery_code,
)

pytestmark = pytest.mark.django_db

RECOVERY_CODE_PATTERN = re.compile(rb"[A-Z2-9]{5}-[A-Z2-9]{5}")


def _enable_totp(user) -> tuple[str, list[str]]:
    """Enable TOTP through the service and return its secret and recovery codes."""
    totp = start_enrollment(user)
    codes = confirm_enrollment(user, totp_code(totp.secret))
    return totp.secret, codes


def _next_code(secret: str) -> str:
    """Return the code for the step after now, usable after enrollment spent the current one."""
    return totp_code(secret, at=timezone.now() + timedelta(seconds=STEP_SECONDS))


def _password_step(client, user) -> HttpResponse:
    """Submit the password step and return its response."""
    return client.post(
        "/login/",
        {"username": user.username, "password": "factory-password"},
    )


def test_confirmed_totp_blocks_session_creation_until_the_code(client, plain_user):
    """A correct password renders the code step and starts no authenticated session."""
    secret, _codes = _enable_totp(plain_user)
    response = _password_step(client, plain_user)
    assert response.status_code == 200
    assert b"Authentication code" in response.content
    assert "_auth_user_id" not in client.session
    assert not UserSession.objects.filter(user=plain_user).exists()

    response = client.post("/login/", {"step": "totp", "code": _next_code(secret)})
    assert response.status_code == 302
    assert client.session["_auth_user_id"] == str(plain_user.pk)
    assert UserSession.objects.filter(user=plain_user, revoked_at__isnull=True).exists()


def test_wrong_code_is_audited_and_does_not_authenticate(client, plain_user):
    """A wrong second factor records a failure and keeps the browser anonymous."""
    _secret, _codes = _enable_totp(plain_user)
    _password_step(client, plain_user)
    response = client.post("/login/", {"step": "totp", "code": "000000"})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session
    assert not UserSession.objects.filter(user=plain_user).exists()
    assert AuthEvent.objects.filter(
        event=EVENT_LOGIN_FAILED,
        user=plain_user,
        details__stage="totp",
    ).exists()


def test_code_failures_use_the_existing_login_throttle(client, plain_user, settings):
    """Wrong codes count toward the identifier limit, blocking even a correct code."""
    secret, _codes = _enable_totp(plain_user)
    settings.DJANKI_LOGIN_FAILURE_LIMIT = 1
    _password_step(client, plain_user)
    client.post("/login/", {"step": "totp", "code": "000000"})

    response = client.post("/login/", {"step": "totp", "code": _next_code(secret)})
    assert response.status_code == 200
    assert b"Too many" in response.content
    assert "_auth_user_id" not in client.session


def test_recovery_code_signs_in_once(client, plain_user):
    """A recovery code authenticates once and is rejected on the next attempt."""
    _secret, codes = _enable_totp(plain_user)
    _password_step(client, plain_user)
    response = client.post("/login/", {"step": "totp", "code": codes[0]})
    assert response.status_code == 302
    assert client.session["_auth_user_id"] == str(plain_user.pk)

    client.post("/logout/")
    _password_step(client, plain_user)
    response = client.post("/login/", {"step": "totp", "code": codes[0]})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session

    response = client.post("/login/", {"step": "totp", "code": codes[1]})
    assert response.status_code == 302
    assert client.session["_auth_user_id"] == str(plain_user.pk)


def test_unconfirmed_enrollment_does_not_gate_login(client, plain_user):
    """An in-progress enrollment leaves ordinary password sign-in unchanged."""
    start_enrollment(plain_user)
    response = _password_step(client, plain_user)
    assert response.status_code == 302
    assert client.session["_auth_user_id"] == str(plain_user.pk)
    assert "_totp_pending" not in client.session


def test_expired_pending_step_requires_a_new_sign_in(client, plain_user):
    """Pending state older than five minutes cannot complete the sign-in."""
    secret, _codes = _enable_totp(plain_user)
    _password_step(client, plain_user)
    session = client.session
    pending = session["_totp_pending"]
    pending["issued_at"] = (timezone.now() - timedelta(minutes=6)).isoformat()
    session["_totp_pending"] = pending
    session.save()

    response = client.post("/login/", {"step": "totp", "code": _next_code(secret)})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session
    assert not UserSession.objects.filter(user=plain_user).exists()


def test_password_change_invalidates_the_pending_step(client, plain_user):
    """A password changed between the two steps cannot complete the old pending sign-in."""
    secret, _codes = _enable_totp(plain_user)
    _password_step(client, plain_user)
    plain_user.set_password("a-new-password")
    plain_user.save(update_fields=["password"])

    response = client.post("/login/", {"step": "totp", "code": _next_code(secret)})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session
    assert not UserSession.objects.filter(user=plain_user).exists()


def test_restart_abandons_the_pending_step(client, plain_user):
    """``?restart=1`` clears pending state so another account can sign in."""
    _secret, _codes = _enable_totp(plain_user)
    _password_step(client, plain_user)
    response = client.get("/login/?restart=1")
    assert response.status_code == 200
    assert "_totp_pending" not in client.session
    assert b"Username" in response.content


def test_preferences_enrollment_confirm_and_disable(client, plain_user):
    """The security section shows the secret, then one-time codes, then disables."""
    client.force_login(plain_user)
    response = client.get("/preferences/?section=security")
    assert response.status_code == 200
    assert b"Not enabled" in response.content

    response = client.post("/preferences/", {"section": "security", "action": "start"})
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    totp = UserTOTP.objects.get(user=plain_user)
    assert totp.is_confirmed is False
    assert totp.secret.encode() in response.content
    assert b"otpauth://totp/" in response.content

    response = client.post(
        "/preferences/",
        {"section": "security", "action": "confirm", "code": totp_code(totp.secret)},
    )
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    totp.refresh_from_db()
    assert totp.is_confirmed
    codes = [match.decode() for match in RECOVERY_CODE_PATTERN.findall(response.content)]
    assert len(codes) == 10

    response = client.post(
        "/preferences/",
        {
            "section": "security",
            "action": "disable",
            "password": "wrong",
            "code": codes[0],
        },
    )
    assert response.status_code == 200
    assert UserTOTP.objects.filter(user=plain_user).exists()

    response = client.post(
        "/preferences/",
        {
            "section": "security",
            "action": "disable",
            "password": "factory-password",
            "code": codes[0],
        },
    )
    assert response.status_code == 302
    assert not UserTOTP.objects.filter(user=plain_user).exists()


def test_preferences_regenerate_replaces_recovery_codes(client, plain_user):
    """Regenerating needs the password and a current code and invalidates old codes."""
    secret, old_codes = _enable_totp(plain_user)
    client.force_login(plain_user)

    response = client.post(
        "/preferences/",
        {
            "section": "security",
            "action": "regenerate",
            "password": "factory-password",
            "code": _next_code(secret),
        },
    )
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    codes = [match.decode() for match in RECOVERY_CODE_PATTERN.findall(response.content)]
    assert len(codes) == 10
    assert not set(codes) & set(old_codes)
    assert not verify_recovery_code(plain_user, old_codes[0])
    assert verify_recovery_code(plain_user, codes[0])


def test_starting_an_enabled_enrollment_does_not_replace_it(client, plain_user):
    """Starting again while enabled is refused and keeps the existing secret."""
    secret, _codes = _enable_totp(plain_user)
    client.force_login(plain_user)
    response = client.post("/preferences/", {"section": "security", "action": "start"})
    assert response.status_code == 302
    totp = UserTOTP.objects.get(user=plain_user)
    assert totp.secret == secret
    assert totp.is_confirmed
