"""Tests for the owner-scoped Special:BotPasswords page."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils import timezone

from apps.user.models import BotCredential
from apps.user.services.credentials import create_bot_credential

pytestmark = pytest.mark.django_db


def _grant_bot(user) -> Permission:
    """Grant ``user.bot`` directly and return the permission row."""
    permission = Permission.objects.get(content_type__app_label="user", codename="bot")
    user.user_permissions.add(permission)
    return permission


def test_page_requires_sign_in():
    """Anonymous readers are sent to the sign-in page."""
    response = Client().get("/special/bot-passwords/")
    assert response.status_code == 302
    assert "/login/" in response["Location"]


def test_create_shows_secret_once_with_no_store(client, user):
    """The secret appears only on the POST response and never in the session."""
    _grant_bot(user)
    client.force_login(user)

    listing = client.get("/special/bot-passwords/")
    assert listing.status_code == 200
    assert listing.context["issued_bot_secret"] is None

    response = client.post(
        "/special/bot-passwords/",
        {"action": "create", "name": "nightly", "days": "30"},
    )

    assert response.status_code == 200
    secret = response.context["issued_bot_secret"]
    assert secret
    assert response["Cache-Control"] == "no-store"
    assert secret in response.content.decode()

    credential = BotCredential.objects.get(user=user, name="nightly")
    assert credential.check_secret(secret)
    assert credential.password_hash not in response.content.decode()

    later = client.get("/special/bot-passwords/")
    assert later.context["issued_bot_secret"] is None
    assert secret not in later.content.decode()
    assert secret not in str(dict(client.session.items()))


def test_creation_requires_the_bot_right(client, plain_user):
    """An account without ``user.bot`` cannot create a credential."""
    client.force_login(plain_user)

    page = client.get("/special/bot-passwords/")
    assert page.status_code == 200
    assert page.context["can_create_bot"] is False
    assert "requires the bot right" in page.content.decode()

    response = client.post(
        "/special/bot-passwords/",
        {"action": "create", "name": "nightly", "days": "30"},
    )
    assert response.status_code == 403
    assert BotCredential.objects.filter(user=plain_user).count() == 0


def test_listing_and_revocation_survive_losing_the_bot_right(client, plain_user):
    """Losing ``user.bot`` hides creation but keeps old credentials manageable."""
    permission = _grant_bot(plain_user)
    credential, _secret = create_bot_credential(
        user=plain_user,
        actor=plain_user,
        name="old-bot",
        expires_at=timezone.now() + timedelta(days=30),
    )
    plain_user.user_permissions.remove(permission)
    client.force_login(plain_user)

    page = client.get("/special/bot-passwords/")
    assert page.status_code == 200
    assert page.context["can_create_bot"] is False
    assert "old-bot" in page.content.decode()
    assert "stay listed and can still be revoked" in page.content.decode()

    response = client.post(
        "/special/bot-passwords/",
        {"action": "revoke", "credential_id": str(credential.credential_id)},
    )
    assert response.status_code == 302
    assert response["Location"] == "/special/bot-passwords/"
    credential.refresh_from_db()
    assert credential.revoked_at is not None


def test_cannot_revoke_another_owners_credential(client, user, plain_user):
    """Revocation is owner-scoped even for a well-formed credential id."""
    _grant_bot(plain_user)
    credential, _secret = create_bot_credential(
        user=plain_user,
        actor=plain_user,
        name="theirs",
        expires_at=timezone.now() + timedelta(days=30),
    )
    _grant_bot(user)
    client.force_login(user)

    response = client.post(
        "/special/bot-passwords/",
        {"action": "revoke", "credential_id": str(credential.credential_id)},
    )

    assert response.status_code == 404
    credential.refresh_from_db()
    assert credential.revoked_at is None


def test_csrf_is_enforced_for_every_mutation(user):
    """A POST without a CSRF token is rejected before the service runs."""
    _grant_bot(user)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    create = client.post(
        "/special/bot-passwords/",
        {"action": "create", "name": "no-csrf", "days": "30"},
    )
    assert create.status_code == 403
    assert BotCredential.objects.filter(user=user).count() == 0


def test_mediawiki_alias_redirects():
    """``/wiki/Special:BotPasswords`` forwards to the canonical route."""
    response = Client().get("/wiki/Special:BotPasswords")
    assert response.status_code == 302
    assert response["Location"] == "/special/bot-passwords/"


def test_preferences_bot_card_links_to_the_special_page(client, user):
    """The shared partial renders in preferences and links to the full page."""
    _grant_bot(user)
    client.force_login(user)

    body = client.get("/preferences/?section=tokens").content.decode()

    assert "Bot passwords" in body
    assert "/special/bot-passwords/" in body
    assert "Manage bot passwords" in body
