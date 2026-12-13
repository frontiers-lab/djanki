"""REST Nuke endpoint tests (ADR 0043)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
NUKE_URL = "/api/v1/pages/nuke/"


def _reader(username: str = "api-nuke-reader"):
    """Return an account that may read but not delete."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_dry_run_previews_without_deleting(api_client, user):
    """``dry_run`` defaults to true and reports matches without writes."""
    first = make_page(title="API Nuke One", author=user)
    second = make_page(title="API Nuke Two", author=user)

    response = api_client.post(
        NUKE_URL,
        {"pattern": "api nuke", "namespace": 0, "limit": 100},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["dry_run"] is True
    assert response.data["matched"] == 2
    assert response.data["deletable"] == 2
    assert {item["page_id"] for item in response.data["pages"]} == {first.pk, second.pk}
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is False
    assert second.is_deleted is False


def test_dry_run_false_deletes_matches(api_client, user):
    """An explicit false ``dry_run`` deletes the previewed pages."""
    first = make_page(title="API Nuke Delete", author=user)
    second = make_page(title="API Nuke Keep", author=user)

    response = api_client.post(
        NUKE_URL,
        {
            "pattern": "API Nuke Delete",
            "namespace": 0,
            "reason": "api cleanup",
            "dry_run": False,
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["dry_run"] is False
    assert response.data["deleted"] == 1
    assert response.data["failed"] == 0
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is False


def test_page_ids_narrow_the_delete_run(api_client, user):
    """An explicit ``page_ids`` list selects a subset of the preview."""
    first = make_page(title="API Nuke Pick One", author=user)
    second = make_page(title="API Nuke Pick Two", author=user)

    response = api_client.post(
        NUKE_URL,
        {
            "pattern": "API Nuke Pick",
            "namespace": 0,
            "dry_run": False,
            "page_ids": [first.pk],
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["deleted"] == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is False


def test_namespace_filter_is_honored(api_client, user):
    """Only the requested namespace is matched."""
    main_page = make_page(title="API Nuke Namespace", author=user)
    talk_page = make_page(title="API Nuke Namespace", namespace=1, author=user)

    response = api_client.post(
        NUKE_URL,
        {"pattern": "API Nuke Namespace", "namespace": 1},
        format="json",
    )

    assert response.status_code == 200
    assert [item["page_id"] for item in response.data["pages"]] == [talk_page.pk]
    assert main_page.pk not in {item["page_id"] for item in response.data["pages"]}


def test_limit_is_clamped_to_500(api_client, user):
    """A limit above the maximum is clamped by the service, not rejected."""
    make_page(title="API Nuke Limit", author=user)

    response = api_client.post(
        NUKE_URL,
        {"pattern": "API Nuke Limit", "namespace": 0, "limit": 9999},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["limit"] == 500


def test_reader_without_delete_permission_is_forbidden(user):
    """The service's up-front delete check returns the standard error envelope."""
    page = make_page(title="API Nuke Forbidden", author=user)
    client = APIClient()
    client.force_authenticate(user=_reader())

    response = client.post(
        NUKE_URL,
        {"pattern": "API Nuke Forbidden", "namespace": 0, "dry_run": False},
        format="json",
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "permission_denied"
    page.refresh_from_db()
    assert page.is_deleted is False
