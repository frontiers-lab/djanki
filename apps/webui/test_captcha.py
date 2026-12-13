"""Tests for the session-based ConfirmEdit-style CAPTCHA gate."""

from __future__ import annotations

import time

import pytest
from django.test import RequestFactory
from django.urls import reverse

from apps.user.models import WikiUser
from apps.webui.captcha import (
    CAPTCHA_EXPIRY_SECONDS,
    CAPTCHA_SESSION_KEY,
    verify_captcha,
)
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def simple_captcha(settings):
    """Turn the simple arithmetic challenge on for one test."""
    settings.DJANKI_CAPTCHA = "simple"


def _answer(client) -> str:
    """Return the answer stored for the client's pending challenge."""
    challenge = client.session[CAPTCHA_SESSION_KEY]
    return str(challenge["answer"])


def _challenge(client) -> dict:
    """Return the client's pending challenge object."""
    challenge = client.session[CAPTCHA_SESSION_KEY]
    assert isinstance(challenge, dict)
    return challenge


def test_disabled_mode_has_no_field_or_session_key(client):
    """The default ``off`` mode leaves the registration form and session untouched."""
    response = client.get("/register/")

    assert response.status_code == 200
    assert b'name="captcha"' not in response.content
    assert CAPTCHA_SESSION_KEY not in client.session


def test_enabled_registration_shows_a_question(client, simple_captcha):
    """Simple mode renders an accessible field and a visible arithmetic question."""
    response = client.get("/register/")
    challenge = _challenge(client)

    assert response.status_code == 200
    assert b'name="captcha"' in response.content
    assert b'aria-describedby="captcha-question captcha-help"' in response.content
    assert str(challenge["question"]).encode() in response.content
    assert b'id="captcha-question"' in response.content


def test_wrong_answer_blocks_registration_and_regenerates(client, simple_captcha):
    """A wrong answer creates no account and replaces the spent challenge."""
    client.get("/register/")
    first = _challenge(client)

    response = client.post(
        "/register/",
        {"username": "newbie", "password": "correct horse battery", "captcha": "9999"},
    )

    assert response.status_code == 400
    assert not WikiUser.objects.filter(username="newbie").exists()
    second = _challenge(client)
    assert second is not first
    assert "captcha" in response.context["form"].errors


def test_missing_answer_blocks_registration(client, simple_captcha):
    """Submitting the form without an answer is rejected as a required field."""
    client.get("/register/")

    response = client.post(
        "/register/",
        {"username": "newbie", "password": "correct horse battery"},
    )

    assert response.status_code == 400
    assert not WikiUser.objects.filter(username="newbie").exists()
    assert b"This field is required." in response.content


def test_expired_answer_is_rejected(client, simple_captcha):
    """A challenge older than the ten-minute window cannot be used."""
    client.get("/register/")
    answer = _answer(client)
    session = client.session
    session[CAPTCHA_SESSION_KEY]["issued_at"] = time.time() - CAPTCHA_EXPIRY_SECONDS - 1
    session.save()

    response = client.post(
        "/register/",
        {"username": "newbie", "password": "correct horse battery", "captcha": answer},
    )

    assert response.status_code == 400
    assert not WikiUser.objects.filter(username="newbie").exists()


def test_correct_answer_registers_and_consumes_the_challenge(client, simple_captcha):
    """A correct answer creates the account and removes the challenge from the session."""
    client.get("/register/")
    answer = _answer(client)

    response = client.post(
        "/register/",
        {"username": "newbie", "password": "correct horse battery", "captcha": answer},
    )

    assert response.status_code == 302
    assert WikiUser.objects.filter(username="newbie").exists()
    assert CAPTCHA_SESSION_KEY not in client.session


def test_challenge_is_one_time_use(client, simple_captcha):
    """The verifier consumes the challenge even when the answer is correct."""
    client.get("/register/")
    answer = _answer(client)
    request = RequestFactory().get("/register/")
    request.session = client.session

    assert verify_captcha(request, answer) is True
    assert verify_captcha(request, answer) is False


def test_forms_carry_the_field_only_when_required():
    """Signed-in callers construct the same forms without a challenge field."""
    from apps.webui.forms import EditPageForm, RegisterForm

    assert "captcha" not in RegisterForm().fields
    assert "captcha" in RegisterForm(captcha_required=True).fields
    assert "captcha" not in EditPageForm().fields
    assert "captcha" in EditPageForm(captcha_required=True).fields


def test_signed_in_edit_is_exempt(client, simple_captcha):
    """A signed-in editor neither sees the field nor needs an answer to save."""
    user = make_user(username="editor", superuser=True, is_staff=True)
    page = make_page(title="Main Page", main="Old", author=user)
    client.force_login(user)
    edit_url = reverse("wiki-edit", kwargs={"title": page.primary_title})

    response = client.get(edit_url)
    assert response.status_code == 200
    assert b'name="captcha"' not in response.content

    response = client.post(
        edit_url,
        {"base_revid": page.current_revision_id, "main": "New", "comment": "test"},
    )
    assert response.status_code == 302


def test_anonymous_create_is_gated(client, simple_captcha, monkeypatch):
    """The /new/ title form needs an answer while anonymous writes are permitted."""
    from apps.webui.views import pages as page_views

    # Anonymous editing is denied by the permission service today; monkeypatch the
    # view's early check so the captcha branch itself is exercised.
    monkeypatch.setattr(page_views, "can", lambda *args, **kwargs: True)

    response = client.get(reverse("wiki-create"))
    assert response.status_code == 200
    assert b'name="captcha"' in response.content
    assert str(_challenge(client)["question"]).encode() in response.content

    response = client.post(
        reverse("wiki-create"),
        {"title": "New Page", "captcha": "9999"},
    )
    # The title form re-renders with errors rather than redirecting to the editor.
    assert response.status_code == 200
    assert "captcha" in response.context["form"].errors

    response = client.post(
        reverse("wiki-create"),
        {"title": "New Page", "captcha": _answer(client)},
    )
    assert response.status_code == 302


def test_anonymous_edit_is_gated(client, simple_captcha, monkeypatch):
    """The editor form needs an answer while anonymous writes are permitted."""
    from apps.webui.views import pages as page_views

    editor = make_user(username="owner", superuser=True)
    page = make_page(title="Gated Page", main="Old", author=editor)
    original_revid = page.current_revision_id
    monkeypatch.setattr(page_views, "can", lambda *args, **kwargs: True)
    edit_url = reverse("wiki-edit", kwargs={"title": page.primary_title})

    response = client.get(edit_url)
    assert response.status_code == 200
    assert b'name="captcha"' in response.content

    response = client.post(
        edit_url,
        {"base_revid": original_revid, "main": "New", "captcha": "9999"},
    )

    assert response.status_code == 400
    page.refresh_from_db()
    assert page.current_revision_id == original_revid


def test_password_reset_wrong_answer_sends_nothing(client, simple_captcha, mailoutbox):
    """A failed light anti-abuse gate stops the reset request before any email."""
    user = make_user(username="reset-user", email="reset@example.com")
    client.get("/password-reset/")

    response = client.post(
        "/password-reset/",
        {"identifier": user.username, "captcha": "9999"},
    )

    assert response.status_code == 200
    assert mailoutbox == []
    assert b'name="captcha"' in response.content


def test_password_reset_correct_answer_sends_the_link(client, simple_captcha, mailoutbox):
    """A correct answer lets the reset request proceed as before."""
    user = make_user(username="reset-user", email="reset@example.com")
    client.get("/password-reset/")

    response = client.post(
        "/password-reset/",
        {"identifier": user.username, "captcha": _answer(client)},
    )

    assert response.status_code == 200
    assert len(mailoutbox) == 1
    assert CAPTCHA_SESSION_KEY not in client.session
