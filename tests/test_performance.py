"""Query-count regression tests for the hot read paths.

Each test asserts a calibrated constant budget twice: once on a small dataset and
once after the dataset grows — the count must not scale with rows, which is exactly
what an N+1 regression would do. When a legitimate change shifts a count, update
the constant deliberately.
"""

import pytest

from tests.factories import make_page, make_revision

pytestmark = pytest.mark.django_db

# Calibrated budgets (include auth/session bookkeeping queries).
PAGE_LIST_QUERIES = 7
PAGE_HISTORY_QUERIES = 5
TITLE_RESOLVE_QUERIES = 4
CATEGORY_MEMBERS_QUERIES = 4


@pytest.fixture
def listing_client(api_client):
    """Return an authenticated client with representative data present."""
    for index in range(3):
        page = make_page(title=f"Perf Page {index}", categories=["Perf"])
        make_revision(page, main="Second version")
    return api_client


def test_page_list_query_budget(listing_client, django_assert_num_queries):
    """The page list query count does not grow with the page count."""
    assert listing_client.get("/api/v1/pages/").status_code == 200
    with django_assert_num_queries(PAGE_LIST_QUERIES):
        listing_client.get("/api/v1/pages/")
    for index in range(3, 6):
        make_page(title=f"Perf Page {index}", categories=["Perf"])
    with django_assert_num_queries(PAGE_LIST_QUERIES):
        response = listing_client.get("/api/v1/pages/")
    assert response.status_code == 200


def test_page_history_query_budget(listing_client, django_assert_num_queries):
    """Revision history does not prefetch slots and stays constant per page."""
    page = make_page(title="Perf History")
    with django_assert_num_queries(PAGE_HISTORY_QUERIES):
        listing_client.get(f"/api/v1/pages/{page.pk}/revisions/")
    for _ in range(3):
        make_revision(page, main=f"Version {page.revision_count + 1}")
    with django_assert_num_queries(PAGE_HISTORY_QUERIES):
        response = listing_client.get(f"/api/v1/pages/{page.pk}/revisions/")
    assert response.status_code == 200


def test_title_resolve_query_budget(listing_client, django_assert_num_queries):
    """Resolving a title through the alias path stays constant."""
    make_page(title="Perf Alias", aliases=["Perf Alias Alt"], main="body")
    with django_assert_num_queries(TITLE_RESOLVE_QUERIES):
        listing_client.get("/api/v1/titles/?title=Perf%20Alias%20Alt")
    make_page(title="Perf Alias Two", aliases=["Perf Alias Alt Two"], main="body")
    with django_assert_num_queries(TITLE_RESOLVE_QUERIES):
        response = listing_client.get("/api/v1/titles/?title=Perf%20Alias%20Alt%20Two")
    assert response.status_code == 200


def test_category_members_query_budget(listing_client, django_assert_num_queries):
    """Category member listing stays constant as membership grows."""
    with django_assert_num_queries(CATEGORY_MEMBERS_QUERIES):
        listing_client.get("/api/v1/categories/members/?title=Perf")
    for index in range(10, 13):
        make_page(title=f"Perf Member {index}", categories=["Perf"])
    with django_assert_num_queries(CATEGORY_MEMBERS_QUERIES):
        response = listing_client.get("/api/v1/categories/members/?title=Perf")
    assert response.status_code == 200


# 15 = the page's own queries plus the shared unread-notification and
# gadget-selection context processors and the per-request expired-grant check
# (issue #26: temporary grants must expire inside a live session); constant
# per page, not per row. The token list carries the same +1 check.
SESSIONS_PAGE_QUERIES = 15
TOKENS_PAGE_QUERIES = 15
TOKEN_LIST_API_QUERIES = 5


def test_sessions_page_query_budget(user, django_assert_num_queries):
    """The active-sessions page does not scale with devices or audit rows."""
    from django.test import Client

    client = Client()
    from datetime import timedelta

    from django.utils import timezone

    from apps.user.models import UserSession
    from apps.user.services.audit import EVENT_LOGIN, record_auth_event

    client.force_login(user)
    client.get("/preferences/")  # warm up session adoption
    for index in range(3):
        UserSession.objects.create(
            session_key=f"perf-session-{index}".ljust(40, "x"),
            user=user,
            device=f"Device {index}",
            last_seen_at=timezone.now(),
            expires_at=timezone.now() + timedelta(days=1),
        )
        record_auth_event(event=EVENT_LOGIN, user=user, device=f"Device {index}")
    with django_assert_num_queries(SESSIONS_PAGE_QUERIES):
        response = client.get("/preferences/?section=sessions")
    assert response.status_code == 200


def test_tokens_page_query_budget(user, django_assert_num_queries):
    """The token page does not scale with the number of credentials."""
    from django.test import Client

    client = Client()
    from datetime import timedelta

    from django.utils import timezone

    from apps.user.models import ApiToken

    client.force_login(user)
    client.get("/preferences/")
    for index in range(3):
        ApiToken.objects.create(
            key=f"perf-token-{index}".ljust(64, "x"),
            user=user,
            label=f"Token {index}",
            expires_at=timezone.now() + timedelta(days=30),
        )
    with django_assert_num_queries(TOKENS_PAGE_QUERIES):
        response = client.get("/preferences/?section=tokens")
    assert response.status_code == 200


def test_token_list_api_query_budget(user, django_assert_num_queries):
    """The token API list does not fetch the owner once per row."""
    from datetime import timedelta

    from django.utils import timezone
    from rest_framework.test import APIClient

    from apps.user.models import ApiToken

    api = APIClient()
    api.force_login(user)
    ApiToken.objects.create(
        key="a" * 64,
        user=user,
        label="One",
        expires_at=timezone.now() + timedelta(days=30),
    )
    api.get("/api/v1/tokens/")
    for index in range(5):
        ApiToken.objects.create(
            key=f"api-token-{index}".ljust(64, "x"),
            user=user,
            label=f"Token {index}",
            expires_at=timezone.now() + timedelta(days=30),
        )
    with django_assert_num_queries(TOKEN_LIST_API_QUERIES):
        response = api.get("/api/v1/tokens/")
    assert response.status_code == 200
