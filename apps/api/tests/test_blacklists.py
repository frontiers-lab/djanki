"""REST error envelope for title and spam blacklist rejections."""

import pytest
from django.test import override_settings

pytestmark = pytest.mark.django_db


@override_settings(DJANKI_TITLE_BLACKLIST=r"^spam")
def test_blocked_title_returns_title_blacklisted_code(api_client):
    """A blacklisted title produces the standard ``{"error": ...}`` envelope."""
    response = api_client.post(
        "/api/v1/pages/",
        {"title": "Spam Page", "main": "Body"},
        format="json",
    )

    assert response.status_code == 400
    assert set(response.data) == {"error"}
    assert response.data["error"]["code"] == "title_blacklisted"
    assert "title" in response.data["error"]["details"]


@override_settings(DJANKI_SPAM_BLACKLIST=r"evil\.example")
def test_blocked_url_returns_spam_detected_code(api_client):
    """A blacklisted external URL produces the standard envelope and code."""
    response = api_client.post(
        "/api/v1/pages/",
        {"title": "Spam Link", "main": "[offer](https://evil.example/offer)"},
        format="json",
    )

    assert response.status_code == 400
    assert set(response.data) == {"error"}
    assert response.data["error"]["code"] == "spam_detected"
    assert response.data["error"]["details"] == {"url": "https://evil.example/offer"}
