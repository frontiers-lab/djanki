"""API tests for profiles, preferences, rights, contributions and patrol."""

from datetime import datetime

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, delete_page, edit_page, suppress_revision
from apps.user.models import GroupGrant
from apps.user.services.preferences import get_preferences
from tests.factories import make_revision, make_user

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


def test_contributions_tag_minor_top_and_namespace_filters(user, plain_user):
    """The contribution filters narrow by tag, minor flag, top status and namespace."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(
        title="Filtered Contributions",
        main_content="one",
        author=plain_user,
        tags=["rollback"],
    ).value
    first = page.current_revision_id
    assert first is not None
    second = edit_page(
        page_id=page.pk,
        author=plain_user,
        base_revid=first,
        main="two",
        minor=True,
    ).value
    talk = create_page(
        title="Talk Contributions",
        main_content="x",
        author=plain_user,
        namespace=1,
    ).value
    client = APIClient()
    client.force_authenticate(user=user)
    base = f"/api/v1/users/{plain_user.pk}/contributions/"

    tagged = client.get(base, {"tag": "rollback"})
    minor_hidden = client.get(base, {"hide_minor": "1"})
    top_only = client.get(base, {"top": "1"})
    namespace = client.get(base, {"namespace": "1"})

    assert [row["revid"] for row in tagged.data["results"]] == [first]
    assert second.pk not in {row["revid"] for row in minor_hidden.data["results"]}
    assert {row["revid"] for row in top_only.data["results"]} == {
        second.pk,
        talk.current_revision_id,
    }
    assert {row["page_id"] for row in namespace.data["results"]} == {talk.pk}


def test_contributions_month_filter(user, plain_user):
    """``year``/``month`` narrows contributions to a calendar month."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(title="Monthly Contributions", main_content="one", author=plain_user).value
    first = page.current_revision_id
    assert first is not None
    second = edit_page(page_id=page.pk, author=plain_user, base_revid=first, main="two").value
    Revision.objects.filter(pk=first).update(
        created_at=timezone.make_aware(datetime(2025, 1, 15, 12))
    )
    Revision.objects.filter(pk=second.pk).update(
        created_at=timezone.make_aware(datetime(2025, 2, 15, 12))
    )
    client = APIClient()
    client.force_authenticate(user=user)

    january = client.get(
        f"/api/v1/users/{plain_user.pk}/contributions/",
        {"month": "2025-01"},
    )

    assert [row["revid"] for row in january.data["results"]] == [first]


def test_contributions_deleted_visibility(user, plain_user):
    """Deleted contributions are visible only to a caller with the review right."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(title="Deleted Contributions", main_content="x", author=plain_user).value
    create_page(title="Live Contributions", main_content="x", author=plain_user)
    hidden = create_page(
        title="Revision Deleted Contributions", main_content="x", author=plain_user
    ).value
    assert hidden.current_revision_id is not None
    Revision.objects.filter(pk=hidden.current_revision_id).update(deleted=True)
    assert page.current_revision_id is not None
    delete_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        reason="test",
    )
    reviewer_client = APIClient()
    reviewer_client.force_authenticate(user=user)
    author_client = APIClient()
    author_client.force_authenticate(user=plain_user)
    base = f"/api/v1/users/{plain_user.pk}/contributions/"

    reviewer_default = reviewer_client.get(base)
    reviewer_deleted = reviewer_client.get(base, {"deleted": "1"})
    author_deleted = author_client.get(base, {"deleted": "1"})

    assert page.pk not in {row["page_id"] for row in reviewer_default.data["results"]}
    assert hidden.pk not in {row["page_id"] for row in reviewer_default.data["results"]}
    assert {row["page_id"] for row in reviewer_deleted.data["results"]} == {
        page.pk,
        hidden.pk,
    }
    assert author_deleted.data["count"] == 0


def test_contributions_hide_suppressed_from_non_reviewers(user, plain_user):
    """Suppressed contributions appear only to callers with the suppress right."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(title="Suppressed Contribution", main_content="x", author=plain_user).value
    assert page.current_revision_id is not None
    suppress_revision(
        revision_id=page.current_revision_id,
        author=user,
        suppressed=True,
        base_revid=page.current_revision_id,
    )
    reader = make_user(username="contribution-reader")
    reader.groups.add(Group.objects.get(name="user"))
    reader_client = APIClient()
    reader_client.force_authenticate(user=reader)
    reviewer_client = APIClient()
    reviewer_client.force_authenticate(user=user)
    base = f"/api/v1/users/{plain_user.pk}/contributions/"

    hidden = reader_client.get(base)
    visible = reviewer_client.get(base)

    assert hidden.data["count"] == 0
    assert visible.data["count"] == 1


def test_contribution_filters_keep_query_budget(user, plain_user, django_assert_max_num_queries):
    """Each contribution filter keeps the listing's query count constant."""
    plain_user.groups.add(Group.objects.get(name="user"))
    page = create_page(
        title="Budget Contributions",
        main_content="one",
        author=plain_user,
        tags=["rollback"],
    ).value
    first = page.current_revision_id
    assert first is not None
    edit_page(
        page_id=page.pk,
        author=plain_user,
        base_revid=first,
        main="two",
        minor=True,
    )
    client = APIClient()
    client.force_authenticate(user=user)
    base = f"/api/v1/users/{plain_user.pk}/contributions/"
    # Warm authentication and interface caches before measuring.
    client.get(base)

    for params in (
        {"tag": "rollback"},
        {"top": "1"},
        {"hide_minor": "1"},
        {"deleted": "1"},
        {"month": "2025-01"},
    ):
        with django_assert_max_num_queries(5):
            response = client.get(base, params)
            assert response.status_code == 200
