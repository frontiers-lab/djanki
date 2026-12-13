"""Browser rollback workflow tests (ADR 0031)."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from apps.core.services.pages import edit_page
from apps.core.services.tags import revision_tag_names
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db

TITLE = "UI Rollback"
HISTORY_PATH = "/history/UI_Rollback"
ROLLBACK_PATH = "/rollback/UI_Rollback"
ROLLBACK_FORM_ACTION = 'action="/rollback/UI%20Rollback"'


def _grant_group(user, name: str = "user"):
    """Add ``user`` to a seeded group so ordinary edits are permitted."""
    user.groups.add(Group.objects.get(name=name))
    return user


def _edited_page(user, target):
    """Create the page then let ``target`` replace its text."""
    page = make_page(title=TITLE, main="Original", author=user)
    revid = page.current_revision_id
    assert revid is not None
    top = edit_page(
        page_id=page.pk,
        author=target,
        base_revid=revid,
        main="Vandalised",
    ).value
    return page, top


def test_history_shows_rollback_form_for_permitted_users(user):
    """A rollbacker sees a CSRF-protected form on the current revision."""
    target = _grant_group(make_user(username="ui-vandal"))
    page, top = _edited_page(user, target)
    client = Client()
    client.force_login(user)

    response = client.get(HISTORY_PATH)

    assert response.status_code == 200
    content = response.content.decode()
    assert ROLLBACK_FORM_ACTION in content
    assert 'name="base_revid"' in content
    assert f'value="{top.pk}"' in content
    assert 'name="user"' in content
    assert 'value="ui-vandal"' in content
    assert "csrfmiddlewaretoken" in content
    assert page.pk


def test_history_hides_rollback_form_without_permission(plain_user, user):
    """A reader/editor without core.rollback sees no rollback action."""
    _grant_group(plain_user)
    target = _grant_group(make_user(username="ui-hidden-vandal"))
    _edited_page(user, target)
    client = Client()
    client.force_login(plain_user)

    response = client.get(HISTORY_PATH)

    assert response.status_code == 200
    assert b'name="base_revid"' not in response.content
    assert b"/rollback/" not in response.content


def test_recent_changes_shows_rollback_form_for_permitted_users(user):
    """Recent changes offers rollback on a page's current revision."""
    target = _grant_group(make_user(username="ui-recent-vandal"))
    _edited_page(user, target)
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")

    assert response.status_code == 200
    content = response.content.decode()
    assert ROLLBACK_FORM_ACTION in content
    assert 'value="ui-recent-vandal"' in content


def test_rollback_post_creates_a_tagged_revision_and_flashes_success(user):
    """The browser route calls the service and reports the result."""
    target = _grant_group(make_user(username="ui-post-vandal"))
    page, top = _edited_page(user, target)
    client = Client()
    client.force_login(user)

    response = client.post(
        ROLLBACK_PATH,
        {"base_revid": top.pk, "user": "ui-post-vandal"},
        follow=True,
    )

    assert response.status_code == 200
    assert "Rolled back edits by ui-post-vandal" in response.content.decode()
    page.refresh_from_db()
    assert page.current_revision_id != top.pk
    revision = page.current_revision
    assert revision is not None
    assert revision_tag_names(revision) == ["rollback"]


def test_rollback_post_requires_csrf(user):
    """CSRF protection applies to the rollback form."""
    target = _grant_group(make_user(username="ui-csrf-vandal"))
    _page, top = _edited_page(user, target)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    # A GET renders the form and installs the CSRF cookie.
    history = client.get(HISTORY_PATH)
    assert history.status_code == 200
    token = client.cookies["csrftoken"].value

    without_token = client.post(
        ROLLBACK_PATH,
        {"base_revid": top.pk, "user": "ui-csrf-vandal"},
    )
    with_token = client.post(
        ROLLBACK_PATH,
        {"base_revid": top.pk, "user": "ui-csrf-vandal"},
        HTTP_X_CSRFTOKEN=token,
    )

    assert without_token.status_code == 403
    assert with_token.status_code == 302


def test_rollback_post_without_permission_is_forbidden(plain_user, user):
    """The route refuses a caller who may edit but not roll back."""
    _grant_group(plain_user)
    target = _grant_group(make_user(username="ui-denied-vandal"))
    _page, top = _edited_page(user, target)
    client = Client()
    client.force_login(plain_user)

    response = client.post(
        ROLLBACK_PATH,
        {"base_revid": top.pk, "user": "ui-denied-vandal"},
    )

    assert response.status_code == 403


def test_rollback_post_unknown_target_flashes_an_error(user):
    """An unknown target username leaves the page unchanged and reports why."""
    target = _grant_group(make_user(username="ui-missing-vandal"))
    page, top = _edited_page(user, target)
    client = Client()
    client.force_login(user)

    response = client.post(
        ROLLBACK_PATH,
        {"base_revid": top.pk, "user": "does-not-exist"},
        follow=True,
    )

    assert response.status_code == 200
    assert "could not be found" in response.content.decode()
    page.refresh_from_db()
    assert page.current_revision_id == top.pk
