"""API tests for revision suppression."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.core.services.pages import create_page
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _reader():
    """Create a reader account without the suppression right."""
    reader = make_user(username="api-suppression-reader")
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def test_revision_suppress_api_toggles_and_returns_summary(api_client, user):
    """The endpoint sets and clears suppression and returns the brief revision."""
    page = create_page(title="API Suppression", main_content="Secret", author=user).value
    revid = page.current_revision_id
    assert revid is not None

    suppressed = api_client.post(
        f"/api/v1/revisions/{revid}/suppress",
        {"suppressed": True, "reason": "privacy"},
        format="json",
    )

    assert suppressed.status_code == 200
    assert suppressed.data["revid"] == revid
    assert suppressed.data["suppressed"] is True
    assert "slots" not in suppressed.data

    restored = api_client.post(
        f"/api/v1/revisions/{revid}/suppress",
        {"suppressed": False},
        format="json",
    )

    assert restored.status_code == 200
    assert restored.data["suppressed"] is False


def test_revision_suppress_api_requires_the_suppress_right(api_client, user):
    """A reader is denied the write and cannot read the suppressed revision afterwards."""
    page = create_page(title="API Hidden Suppression", main_content="Secret", author=user).value
    revid = page.current_revision_id
    assert revid is not None
    api_client.post(
        f"/api/v1/revisions/{revid}/suppress",
        {"suppressed": True},
        format="json",
    )

    reader_client = APIClient()
    reader_client.force_authenticate(user=_reader())

    denied = reader_client.post(
        f"/api/v1/revisions/{revid}/suppress",
        {"suppressed": False},
        format="json",
    )
    hidden = reader_client.get(f"/api/v1/revisions/{revid}/")

    assert denied.status_code == 403
    assert denied.data["error"]["code"] == "permission_denied"
    assert hidden.status_code in {403, 404}

    anonymous = APIClient().post(
        f"/api/v1/revisions/{revid}/suppress",
        {"suppressed": False},
        format="json",
    )
    assert anonymous.status_code == 403
