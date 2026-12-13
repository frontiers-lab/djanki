"""REST administration coverage for revision change tags (ADR 0034)."""

import pytest
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.core.models.tag import ChangeTag
from apps.core.services.pages import create_page, delete_page, suppress_revision
from apps.core.services.tags import (
    apply_revision_tags,
    define_change_tag,
    set_change_tag_active,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _reader(username: str = "tag-reader"):
    """Return an account that may read but not manage change tags."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    client = APIClient()
    client.force_authenticate(user=user)
    return user, client


def test_tag_list_exposes_fields_and_filters(api_client, user):
    """The registry list returns names, metadata, state and usage counts."""
    define_change_tag(
        name="audit-one",
        display_name="Audit one",
        description="First",
        actor=user,
    )
    define_change_tag(name="audit-two", actor=user)
    set_change_tag_active(name="audit-two", active=False, actor=user)

    response = api_client.get("/api/v1/tags/", {"name": "audit-one"})
    assert response.status_code == 200
    assert response.data["count"] == 1
    row = response.data["results"][0]
    assert row["name"] == "audit-one"
    assert row["display_name"] == "Audit one"
    assert row["description"] == "First"
    assert row["active"] is True
    assert row["usage_count"] == 0
    assert row["defined_by"] == user.pk

    inactive = api_client.get("/api/v1/tags/", {"active": "false"})
    names = {row["name"] for row in inactive.data["results"]}
    assert "audit-two" in names
    assert "audit-one" not in names

    invalid = api_client.get("/api/v1/tags/", {"active": "maybe"})
    assert invalid.status_code == 400
    assert invalid.data["error"]["code"] == "validation_error"


def test_tag_usage_count_excludes_deleted_and_suppressed(api_client, user):
    """Public usage counts never include hidden revisions or deleted pages."""
    visible = create_page(
        title="Tag Count Visible", main_content="x", author=user, tags=["rollback"]
    ).value
    suppressed = create_page(
        title="Tag Count Suppressed", main_content="x", author=user, tags=["rollback"]
    ).value
    deleted = create_page(
        title="Tag Count Deleted", main_content="x", author=user, tags=["rollback"]
    ).value
    assert suppressed.current_revision_id is not None
    suppress_revision(revision_id=suppressed.current_revision_id, author=user)
    assert deleted.current_revision_id is not None
    delete_page(
        page_id=deleted.pk,
        author=user,
        base_revid=deleted.current_revision_id,
    )

    response = api_client.get("/api/v1/tags/", {"name": "rollback"})
    assert response.status_code == 200
    row = next(row for row in response.data["results"] if row["name"] == "rollback")
    assert row["usage_count"] == 1
    assert visible.current_revision_id


def test_tag_list_paginates_and_counts_usage(api_client, user):
    """List pagination follows DRF defaults and usage counts revision rows."""
    page = create_page(
        title="Tagged API Page",
        main_content="one",
        author=user,
        tags=["rollback"],
    ).value
    revision = page.current_revision
    assert revision is not None
    apply_revision_tags(revision, ["rollback"], user)

    response = api_client.get("/api/v1/tags/", {"name": "rollback"})
    assert response.status_code == 200
    assert response.data["results"][0]["usage_count"] == 1

    ChangeTag.objects.bulk_create([ChangeTag(name=f"bulk-{index:03d}") for index in range(55)])
    first = api_client.get("/api/v1/tags/")
    assert first.status_code == 200
    assert first.data["count"] >= 60
    assert len(first.data["results"]) == 50
    assert first.data["next"] is not None

    second = api_client.get("/api/v1/tags/", {"page": 2})
    assert second.status_code == 200
    assert second.data["results"]


def test_define_and_update_tag_through_rest(api_client, user):
    """POST creates a tag and updates only supplied presentation fields."""
    created = api_client.post(
        "/api/v1/tags/",
        {"name": "rest-defined", "display_name": "Rest", "description": "First text"},
        format="json",
    )
    assert created.status_code == 200
    assert created.data["name"] == "rest-defined"
    assert created.data["display_name"] == "Rest"

    updated = api_client.post(
        "/api/v1/tags/",
        {"name": "rest-defined", "display_name": "Rest updated"},
        format="json",
    )
    assert updated.status_code == 200
    assert updated.data["display_name"] == "Rest updated"
    assert updated.data["description"] == "First text"

    tag = ChangeTag.objects.get(name="rest-defined")
    assert tag.defined_by == user
    assert tag.active is True

    invalid = api_client.post(
        "/api/v1/tags/",
        {"name": "not a slug"},
        format="json",
    )
    assert invalid.status_code == 400
    assert invalid.data["error"]["code"] == "validation_error"
    assert "name" in invalid.data["error"]["details"]


def test_patch_activates_and_deactivates_without_deleting_history(api_client, user):
    """PATCH toggles the active flag and unknown tags produce unknown_tag."""
    define_change_tag(name="rest-toggle", actor=user)
    page = create_page(
        title="Toggle Tagged Page",
        main_content="body",
        author=user,
        tags=["rest-toggle"],
    ).value
    assert page.current_revision_id is not None

    deactivated = api_client.patch(
        "/api/v1/tags/rest-toggle/",
        {"active": False},
        format="json",
    )
    assert deactivated.status_code == 200
    assert deactivated.data["active"] is False
    assert deactivated.data["usage_count"] == 1
    assert ChangeTag.objects.filter(name="rest-toggle").exists()

    activated = api_client.patch(
        "/api/v1/tags/rest-toggle/",
        {"active": True},
        format="json",
    )
    assert activated.status_code == 200
    assert activated.data["active"] is True

    missing = api_client.patch(
        "/api/v1/tags/does-not-exist/",
        {"active": False},
        format="json",
    )
    assert missing.status_code == 400
    assert missing.data["error"]["code"] == "unknown_tag"


def test_tag_management_requires_permission(user):
    """A reader may list tags but not define or toggle them."""
    reader, client = _reader()
    define_change_tag(name="rest-managed", actor=user)

    assert client.get("/api/v1/tags/").status_code == 200

    denied_create = client.post(
        "/api/v1/tags/",
        {"name": "rest-denied"},
        format="json",
    )
    assert denied_create.status_code == 403
    assert denied_create.data["error"]["code"] == "permission_denied"

    denied_patch = client.patch(
        "/api/v1/tags/rest-managed/",
        {"active": False},
        format="json",
    )
    assert denied_patch.status_code == 403
    assert denied_patch.data["error"]["code"] == "permission_denied"
    assert reader.has_perm("core.manage_change_tags") is False
    assert ChangeTag.objects.get(name="rest-managed").active is True


def test_tag_revisions_lists_applications_and_respects_visibility(api_client, user):
    """The auditor list returns application metadata for visible revisions only."""
    visible = create_page(
        title="Visible Tagged",
        main_content="body",
        author=user,
        tags=["mw-replace"],
    ).value
    hidden = create_page(
        title="Deleted Tagged",
        main_content="body",
        author=user,
        tags=["mw-replace"],
    ).value
    hidden_revid = hidden.current_revision_id
    assert hidden_revid is not None
    delete_page(page_id=hidden.pk, author=user, base_revid=hidden_revid)

    response = api_client.get("/api/v1/tags/mw-replace/revisions/")
    assert response.status_code == 200
    revids = [row["revid"] for row in response.data["results"]]
    assert visible.current_revision_id in revids
    assert hidden_revid not in revids
    row = next(
        row for row in response.data["results"] if row["revid"] == visible.current_revision_id
    )
    assert row["tag"] == "mw-replace"
    assert row["page_id"] == visible.pk
    assert row["applied_by"] == user.pk

    missing = api_client.get("/api/v1/tags/does-not-exist/revisions/")
    assert missing.status_code == 400
    assert missing.data["error"]["code"] == "unknown_tag"


def test_tag_list_query_budget(api_client, user, django_assert_num_queries):
    """The tag registry listing does not count usage per row."""
    define_change_tag(name="budget-a", actor=user)
    api_client.get("/api/v1/tags/")  # warm authentication state

    with django_assert_num_queries(3):
        first = api_client.get("/api/v1/tags/")
    assert first.status_code == 200

    ChangeTag.objects.bulk_create([ChangeTag(name=f"budget-{index:03d}") for index in range(10)])
    with django_assert_num_queries(3):
        second = api_client.get("/api/v1/tags/")
    assert second.status_code == 200
    assert len(second.data["results"]) >= 11
