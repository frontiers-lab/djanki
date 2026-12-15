"""Tests for the API token REST endpoints."""

import pytest
from rest_framework.test import APIClient

from apps.user.services.tokens import create_api_token

pytestmark = pytest.mark.django_db


def test_list_hides_keys_and_create_returns_once(plain_user):
    """The plaintext key appears only in the creation response."""
    api = APIClient()
    api.force_login(plain_user)
    created = api.post("/api/v1/tokens/", {"label": "cli", "days": 30}, format="json")
    assert created.status_code == 201
    assert "key" in created.json()
    listing = api.get("/api/v1/tokens/")
    assert listing.status_code == 200
    assert all("key" not in item for item in listing.json()["results"])


def test_cannot_revoke_another_users_token(user, plain_user):
    """Another user's token is invisible and cannot be revoked."""
    api = APIClient()
    api.force_login(user)
    token, _ = create_api_token(user=plain_user, label="cli", days=30, actor=plain_user)
    response = api.delete(f"/api/v1/tokens/{token.pk}/")
    assert response.status_code == 404


def test_cannot_rotate_another_users_token(user, plain_user):
    """A non-owner cannot rotate the token or create a replacement."""
    api = APIClient()
    api.force_login(user)
    token, _ = create_api_token(user=plain_user, label="cli", days=30, actor=plain_user)
    original_ids = set(plain_user.api_tokens.values_list("pk", flat=True))

    response = api.post(f"/api/v1/tokens/{token.pk}/rotate/", {"days": 30}, format="json")

    assert response.status_code == 404
    token.refresh_from_db()
    assert token.revoked_at is None
    assert set(plain_user.api_tokens.values_list("pk", flat=True)) == original_ids


def test_rotate_endpoint_returns_new_key(plain_user):
    """Rotation through the API returns the replacement secret once."""
    api = APIClient()
    api.force_login(plain_user)
    token, _ = create_api_token(user=plain_user, label="cli", days=30, actor=plain_user)
    response = api.post(f"/api/v1/tokens/{token.pk}/rotate/", {"days": 30}, format="json")
    assert response.status_code == 201
    assert "key" in response.json()
    token.refresh_from_db()
    assert token.revoked_at is not None


def test_expired_token_is_rejected_with_403(plain_user):
    """An expired token raises AuthenticationFailed; DRF reports it as 403.

    Session authentication is first in the chain and supplies no challenge, so
    DRF's 401/403 downgrade keeps MediaWiki-compatible 403 responses.
    """
    from datetime import timedelta

    from django.utils import timezone

    from apps.user.models import ApiToken

    token = ApiToken.objects.create(
        key="9" * 64,
        user=plain_user,
        label="expired",
        expires_at=timezone.now() - timedelta(seconds=1),
    )
    api = APIClient()
    response = api.get("/api/v1/tokens/", HTTP_AUTHORIZATION=f"Token {token.key}")
    assert response.status_code == 403
