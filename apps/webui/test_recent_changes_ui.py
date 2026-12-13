"""Browser recent-changes rendering for interleaved revision and log rows."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from apps.core.services.pages import create_page, delete_page
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def test_recent_changes_interleaves_log_rows_by_default(user, plain_user):
    """The default page includes log rows with a log-type chip and target link."""
    create_page(title="Recent UI Page", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="ui-block-reason")
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")
    body = response.content.decode()

    assert response.status_code == 200
    assert "Recent UI Page" in body
    assert "ui-block-reason" in body
    assert "Block log" in body
    assert "/contributions/bob" in body
    assert body.index("ui-block-reason") < body.index("Recent UI Page")


def test_recent_changes_hidelog_keeps_revision_rows(user, plain_user):
    """``hidelog=1`` removes log rows but keeps revisions."""
    create_page(title="Kept Revision", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="hidden-block-reason")
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/", {"hidelog": "1"})
    body = response.content.decode()

    assert "Kept Revision" in body
    assert "hidden-block-reason" not in body


def test_recent_changes_logtype_filters_log_rows(user, plain_user):
    """``logtype`` narrows log rows without removing revisions."""
    create_page(title="Typed Revision", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="typed-block-reason")
    client = Client()
    client.force_login(user)

    blocks = client.get("/recent-changes/", {"logtype": "block"})
    uploads = client.get("/recent-changes/", {"logtype": "upload"})

    assert "typed-block-reason" in blocks.content.decode()
    assert "Typed Revision" in blocks.content.decode()
    assert "typed-block-reason" not in uploads.content.decode()
    assert "Typed Revision" in uploads.content.decode()


def test_recent_changes_visibility_for_reader_and_sysop(user, plain_user):
    """Block rows require the block right; delete rows require deleted review."""
    page = create_page(title="Deleted Secret Page", main_content="x", author=user).value
    assert page.current_revision is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision.pk)
    block_user(target=plain_user, blocked_by=user, reason="privileged-block-reason")
    reader = _member("user", "ui-reader")
    sysop = _member("sysop", "ui-sysop")

    anonymous = Client().get("/recent-changes/")
    reader_response = Client()
    reader_response.force_login(reader)
    reader_body = reader_response.get("/recent-changes/").content.decode()
    sysop_client = Client()
    sysop_client.force_login(sysop)
    sysop_body = sysop_client.get("/recent-changes/").content.decode()

    assert "privileged-block-reason" not in anonymous.content.decode()
    assert "privileged-block-reason" not in reader_body
    assert "Deleted Secret Page" not in reader_body
    assert "privileged-block-reason" in sysop_body
    assert "Deleted Secret Page" in sysop_body


def test_recent_changes_empty_state():
    """A wiki with no rows renders the empty state."""
    response = Client().get("/recent-changes/")

    assert response.status_code == 200
    assert "No changes match these filters" in response.content.decode()
