"""REST rollback endpoint tests."""

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.core.services.pages import edit_page
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _grant_group(user, name: str = "user"):
    """Add ``user`` to a seeded group so ordinary edits are permitted."""
    user.groups.add(Group.objects.get(name=name))
    return user


def _edited_page(user, target, *, title: str = "API Rollback"):
    """Create a page then let ``target`` replace its text."""
    page = make_page(title=title, main="Original", author=user)
    revid = page.current_revision_id
    assert revid is not None
    top = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="Vandalised",
    ).value
    return page, top


def test_rollback_endpoint_by_user_id(api_client, user):
    """The endpoint reverts the target's edit and returns the new revision."""
    target = _grant_group(make_user(username="api-vandal"))
    page, top = _edited_page(user, target)

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user_id": target.pk},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["parent_revid"] == top.pk
    assert response.data["tags"] == ["rollback"]
    assert response.data["author"] == user.username

    page.refresh_from_db()
    assert page.current_revision_id == response.data["revid"]
    refreshed = api_client.get(f"/api/v1/pages/{page.pk}/")
    assert refreshed.data["current_revision"]["revid"] == response.data["revid"]


def test_rollback_endpoint_by_username_and_summary(api_client, user):
    """``user`` names the target and ``summary`` overrides the default comment."""
    target = _grant_group(make_user(username="named-vandal"))
    page, top = _edited_page(user, target, title="API Rollback Named")

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {
            "base_revid": top.pk,
            "user": "named-vandal",
            "summary": "Reverted vandalism",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["comment"] == "Reverted vandalism"


def test_rollback_endpoint_conflict(api_client, user):
    """A stale base revision returns the standard 409 envelope."""
    target = _grant_group(make_user(username="api-conflict"))
    page = make_page(title="API Rollback Conflict", main="Original", author=user)
    revid = page.current_revision_id
    assert revid is not None
    first = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="One",
    ).value
    second = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=first.pk,
        main="Two",
    ).value

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": first.pk, "user_id": target.pk},
        format="json",
    )

    assert response.status_code == 409
    assert response.data["error"]["code"] == "edit_conflict"
    assert response.data["error"]["details"]["current_revid"] == second.pk


def test_rollback_endpoint_requires_permission(plain_user, user):
    """A signed-in editor without core.rollback gets 403."""
    target = _grant_group(make_user(username="api-denied-vandal"))
    page, top = _edited_page(user, target, title="API Rollback Denied")
    client = APIClient()
    client.force_authenticate(user=plain_user)

    response = client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user_id": target.pk},
        format="json",
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "permission_denied"


def test_rollback_endpoint_validation(api_client, user):
    """Missing target identifiers and unknown accounts fail explicitly."""
    target = _grant_group(make_user(username="api-validation"))
    page, top = _edited_page(user, target, title="API Rollback Validation")

    missing_target = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk},
        format="json",
    )
    unknown_target = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user": "nobody"},
        format="json",
    )
    both_targets = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user_id": target.pk, "user": target.username},
        format="json",
    )
    missing_base = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"user_id": target.pk},
        format="json",
    )

    assert missing_target.status_code == 400
    assert "user" in missing_target.data["error"]["details"]
    assert unknown_target.status_code == 400
    assert "user" in unknown_target.data["error"]["details"]
    assert both_targets.status_code == 400
    assert missing_base.status_code == 400
    assert "base_revid" in missing_base.data["error"]["details"]


def test_rollback_endpoint_rejects_top_revision_by_another_user(api_client, user):
    """The newest revision must belong to the requested target."""
    target = _grant_group(make_user(username="api-stale"))
    page = make_page(title="API Rollback Stale", main="Original", author=target)
    revid = page.current_revision_id
    assert revid is not None
    target_revision = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="Target",
    ).value
    top = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=target_revision.pk,
        main="Later",
    ).value

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user_id": target.pk},
        format="json",
    )

    assert response.status_code == 400
    assert response.data["error"]["code"] == "rollback_error"


def test_rollback_endpoint_deleted_page(api_client, user):
    """A deleted page cannot be edited through rollback."""
    target = _grant_group(make_user(username="api-deleted"))
    page, top = _edited_page(user, target, title="API Rollback Deleted")
    deleted = api_client.delete(
        f"/api/v1/pages/{page.pk}/",
        {"base_revid": top.pk},
        format="json",
    )
    assert deleted.status_code == 204

    response = api_client.post(
        f"/api/v1/pages/{page.pk}/rollback",
        {"base_revid": top.pk, "user_id": target.pk},
        format="json",
    )

    assert response.status_code == 403
    assert response.data["error"]["code"] == "permission_denied"
