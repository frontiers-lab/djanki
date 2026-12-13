"""API tests for profiles, preferences, rights, contributions and patrol."""

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from rest_framework.test import APIClient

from apps.core.services.pages import create_page
from apps.user.models import GroupGrant
from apps.user.services.preferences import get_preferences
from tests.factories import make_revision

pytestmark = pytest.mark.django_db
User = get_user_model()


def test_user_detail_and_groups(user, api_client):
    """The profile endpoint exposes groups and edit counts."""
    create_page(title="Profile Page", main_content="x", author=user)

    detail = api_client.get(f"/api/v1/users/{user.pk}/")
    groups = api_client.get("/api/v1/groups/")

    assert detail.status_code == 200
    assert detail.data["username"] == user.username
    assert detail.data["edit_count"] == 1
    assert groups.status_code == 200
    assert any(row["name"] == "sysop" for row in groups.data)


def test_rights_get_and_post_require_permission(user, plain_user):
    """Reading rights is public; changing them needs the rights permission."""
    plain_user.groups.add(Group.objects.get(name="user"))
    plain_client = APIClient()
    plain_client.force_authenticate(user=plain_user)
    read = plain_client.get(f"/api/v1/users/{plain_user.pk}/rights/")
    denied = plain_client.post(
        f"/api/v1/users/{plain_user.pk}/rights/",
        {"add": ["sysop"], "reason": "nope"},
        format="json",
    )
    assert read.status_code == 200
    assert denied.status_code == 403

    client = APIClient()
    client.force_authenticate(user=user)
    granted = client.post(
        f"/api/v1/users/{plain_user.pk}/rights/",
        {"add": ["sysop"], "reason": "trusted"},
        format="json",
    )
    assert granted.status_code == 200
    assert "sysop" in granted.data["groups"]
    assert GroupGrant.objects.filter(user=plain_user, group__name="sysop").exists()


def test_preferences_get_and_patch(plain_user):
    """Preferences are readable and patchable by their owner only."""
    client = APIClient()
    client.force_authenticate(user=plain_user)

    read = client.get("/api/v1/users/me/preferences/")
    patched = client.patch(
        "/api/v1/users/me/preferences/",
        {"rc_days": 14, "rc_hide_bots": True},
        format="json",
    )

    assert read.status_code == 200
    assert patched.status_code == 200
    assert get_preferences(plain_user).rc_days == 14
    assert get_preferences(plain_user).rc_hide_bots is True

    anonymous = APIClient().get("/api/v1/users/me/preferences/")
    assert anonymous.status_code in (401, 403)


def test_contributions_and_patrol(user, plain_user):
    """Contributions are paginated and patrol updates the revision."""
    from apps.user.services.blocks import block_user

    plain_user.groups.add(Group.objects.get(name="user"))
    revision = create_page(
        title="Contrib Page", main_content="x", author=plain_user
    ).value.current_revision
    assert revision is not None

    client = APIClient()
    client.force_authenticate(user=user)
    contributions = client.get(f"/api/v1/users/{plain_user.pk}/contributions/")
    patrolled = client.post(
        f"/api/v1/revisions/{revision.pk}/patrol",
        {"patrolled": True},
        format="json",
    )

    assert contributions.status_code == 200
    assert contributions.data["count"] == 1
    assert patrolled.status_code == 200
    revision.refresh_from_db()
    assert revision.patrolled is True

    blocker = User.objects.create_superuser(username="blocker", password="test-password")
    block_user(target=user, blocked_by=blocker)
    blocked = client.post(
        f"/api/v1/revisions/{revision.pk}/patrol",
        {"patrolled": False},
        format="json",
    )
    assert blocked.status_code == 403


def test_contributions_prefetch_tags(user, plain_user, django_assert_num_queries):
    """Contributions expose tags without issuing one query per revision."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(
        title="Tagged Contributions",
        main_content="base",
        author=plain_user,
        tags=["rollback"],
    ).value
    for index in range(3):
        make_revision(page, main=f"version {index}", tags=["rollback"])

    client = APIClient()
    client.force_authenticate(user=user)
    # Warm authentication state before measuring.
    client.get(f"/api/v1/users/{plain_user.pk}/contributions/")

    with django_assert_num_queries(5):
        response = client.get(f"/api/v1/users/{plain_user.pk}/contributions/")

    assert response.status_code == 200
    assert len(response.data["results"]) == 4
    assert all(row["tags"] == ["rollback"] for row in response.data["results"])
