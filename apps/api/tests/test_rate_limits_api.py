"""REST and MediaWiki error shapes for rate-limited writes (ADR 0061)."""

from __future__ import annotations

import pytest
from django.core.cache import cache

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_rate_limit_cache(monkeypatch):
    """Keep counters isolated and pin the fixed window away from a boundary."""
    cache.clear()
    monkeypatch.setattr("apps.core.services.rate_limits._now", lambda: 1_000_000.0)
    yield
    cache.clear()


def test_rest_write_returns_429(api_client, settings):
    """REST writes keep the project envelope and add ``Retry-After``."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [1, 60]}}

    created = api_client.post(
        "/api/v1/pages/",
        {"title": "REST Limited", "main": "first"},
        format="json",
    )
    assert created.status_code == 201

    blocked = api_client.post(
        "/api/v1/pages/",
        {"title": "REST Limited Two", "main": "second"},
        format="json",
    )

    assert blocked.status_code == 429
    assert blocked.data["error"]["code"] == "ratelimited"
    assert blocked.data["error"]["details"]["action"] == "edit"
    assert blocked.data["error"]["details"]["retry_after"] >= 1
    assert int(blocked["Retry-After"]) >= 1


def test_mediawiki_edit_returns_ratelimited_with_http_200(api_client, settings):
    """The Action API translates the domain error and keeps its HTTP-200 convention."""
    settings.DJANKI_RATE_LIMITS = {"edit": {"user": [1, 60]}}

    first = api_client.post(
        "/api.php",
        {"action": "edit", "title": "Compat Limited One", "text": "first"},
        format="json",
    )
    assert first.status_code == 200
    assert first.data["edit"]["result"] == "Success"

    blocked = api_client.post(
        "/api.php",
        {"action": "edit", "title": "Compat Limited Two", "text": "second"},
        format="json",
    )

    assert blocked.status_code == 200
    assert blocked.data["error"]["code"] == "ratelimited"
    assert blocked.data["error"]["details"]["action"] == "edit"
    assert int(blocked["Retry-After"]) >= 1
