"""MediaWiki ``list=recentchanges`` interleaving and log-row coverage."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models.revision import Revision
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.special.models import OperationLog
from apps.user.services.blocks import block_user
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    member = make_user(username=username)
    member.groups.add(Group.objects.get(name=group_name))
    return member


def _query(client, **params):
    """Call ``action=query&list=recentchanges`` with the given parameters."""
    return client.get("/api.php", {"action": "query", "list": "recentchanges", **params})


def test_recentchanges_defaults_to_interleaved_rows(api_client, user, plain_user):
    """The default stream contains edit and log rows in one newest-first list."""
    create_page(title="MW RC Interleave", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user, reason="mw-rc-block")
    operation = OperationLog.objects.get(event="user.blocked")
    operation.created_at = timezone.now() + timedelta(minutes=1)
    operation.save(update_fields=["created_at"])

    response = _query(api_client)

    assert response.status_code == 200
    rows = response.data["query"]["recentchanges"]
    assert [row["type"] for row in rows[:2]] == ["log", "edit"]
    log_row = rows[0]
    assert log_row["logtype"] == "block"
    assert log_row["logaction"] == "block"
    assert log_row["revid"] is None
    assert log_row["user"] == user.username
    assert log_row["comment"] == "mw-rc-block"
    assert log_row["details"]["block_id"]
    assert "pageid" not in log_row


def test_recentchanges_rctype_selects_one_source(api_client, user, plain_user):
    """``rctype=revision`` keeps the old edit feed and ``log`` keeps only logs."""
    create_page(title="MW RC Type", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user)

    revisions = _query(api_client, rctype="revision")
    logs = _query(api_client, rctype="log")

    assert {row["type"] for row in revisions.data["query"]["recentchanges"]} == {"edit"}
    assert {row["type"] for row in logs.data["query"]["recentchanges"]} == {"log"}
    assert all(row["revid"] is None for row in logs.data["query"]["recentchanges"])


def test_recentchanges_rclogtype_filters_and_rejects_unknown(api_client, user, plain_user):
    """``rclogtype`` narrows log rows and an unknown type is a validation error."""
    create_page(title="MW RC Logtype", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user)

    blocks = _query(api_client, rclogtype="block", rctype="log")
    uploads = _query(api_client, rclogtype="upload", rctype="log")
    unknown = _query(api_client, rclogtype="nope", rctype="log")

    assert all(row["logtype"] == "block" for row in blocks.data["query"]["recentchanges"])
    assert uploads.data["query"]["recentchanges"] == []
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert "rclogtype" in unknown.data["error"]["details"]


def test_recentchanges_hidelog_flag(api_client, user, plain_user):
    """``rchide=hidelog`` drops log rows; ``rcshow=hidelog`` restores them."""
    create_page(title="MW RC Hidelog", main_content="x", author=user)
    block_user(target=plain_user, blocked_by=user)

    hidden = _query(api_client, rchide="hidelog")
    shown = _query(api_client, rchide="hidelog", rcshow="hidelog")

    assert {row["type"] for row in hidden.data["query"]["recentchanges"]} == {"edit"}
    assert {row["type"] for row in shown.data["query"]["recentchanges"]} == {"edit", "log"}


def test_recentchanges_continuation_partitions_the_union(api_client, user, plain_user):
    """Offset continuation returns every merged row exactly once, in order."""
    base = timezone.now()
    for index in range(3):
        page = create_page(title=f"MW Cont {index}", main_content="x", author=user).value
        assert page.current_revision is not None
        Revision.objects.filter(pk=page.current_revision.pk).update(
            created_at=base - timedelta(minutes=index * 2)
        )
    for index in range(3):
        OperationLog.objects.create(
            event="user.rights_changed",
            target_type="user",
            target_id=plain_user.pk,
            target_title=plain_user.username,
            actor=user,
            actor_name=user.username,
            created_at=base - timedelta(minutes=index * 2 + 1),
        )

    whole = _query(api_client, rclimit=20).data["query"]["recentchanges"]
    collected: list[dict] = []
    offset = 0
    for _ in range(4):
        response = _query(api_client, rclimit=2, rccontinue=offset)
        collected.extend(response.data["query"]["recentchanges"])
        token = response.data.get("continue", {}).get("rccontinue")
        if token is None:
            break
        offset = token

    assert [(row["type"], row.get("revid"), row.get("logid")) for row in collected] == [
        (row["type"], row.get("revid"), row.get("logid")) for row in whole
    ]
    assert len(collected) == 6


def test_recentchanges_tag_filter_keeps_revision_rows(api_client, user, plain_user):
    """``rctag`` applies to revision applications and omits log rows."""
    tagged = create_page(
        title="MW RC Tagged", main_content="x", author=user, tags=["rollback"]
    ).value
    assert tagged.current_revision is not None
    block_user(target=plain_user, blocked_by=user)

    response = _query(api_client, rctag="rollback")

    rows = response.data["query"]["recentchanges"]
    assert [row["revid"] for row in rows] == [tagged.current_revision.pk]
    assert rows[0]["tags"] == ["rollback"]


def test_recentchanges_log_visibility_by_rights(user, plain_user):
    """Delete and block log rows follow the same visibility as dedicated logs."""
    page = create_page(title="MW RC Deleted", main_content="x", author=user).value
    assert page.current_revision is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision.pk)
    block_user(target=plain_user, blocked_by=user)
    reader = _member("user", "mw-rc-reader")
    sysop = _member("sysop", "mw-rc-sysop")
    reader_client = APIClient()
    reader_client.force_authenticate(user=reader)
    sysop_client = APIClient()
    sysop_client.force_authenticate(user=sysop)

    anonymous_rows = _query(APIClient(), rctype="log").data["query"]["recentchanges"]
    reader_rows = _query(reader_client, rctype="log").data["query"]["recentchanges"]
    sysop_rows = _query(sysop_client, rctype="log").data["query"]["recentchanges"]

    assert anonymous_rows == []
    assert reader_rows == []
    event_rows = {row["logtype"] for row in sysop_rows}
    assert {"delete", "block"} <= event_rows


def test_recentchanges_log_row_carries_pageid_for_page_targets(api_client, user):
    """A page-target log row exposes ``pageid`` and the move details."""
    page = create_page(title="MW RC Move", main_content="x", author=user).value
    OperationLog.objects.create(
        event="page.moved",
        target_type="page",
        target_id=page.pk,
        target_title="MW RC Move",
        actor=user,
        actor_name=user.username,
        reason="renamed",
        details={"old_title": "Old", "new_title": "MW RC Move"},
        created_at=timezone.now() + timedelta(minutes=1),
    )

    rows = _query(api_client, rctype="log", rclogtype="move").data["query"]["recentchanges"]

    assert rows[0]["pageid"] == page.pk
    assert rows[0]["title"] == "MW RC Move"
    assert rows[0]["details"]["old_title"] == "Old"


def test_recentchanges_rcstart_and_rcend_bound_the_stream(api_client, user):
    """``rcstart`` is the newer bound and ``rcend`` the older one."""
    base = timezone.now()
    older = create_page(title="MW RC Older", main_content="x", author=user).value
    middle = create_page(title="MW RC Middle", main_content="x", author=user).value
    newer = create_page(title="MW RC Newer", main_content="x", author=user).value
    for page, offset in ((older, 2), (middle, 1), (newer, 0)):
        assert page.current_revision is not None
        Revision.objects.filter(pk=page.current_revision.pk).update(
            created_at=base - timedelta(hours=offset)
        )

    response = _query(
        api_client,
        rclimit=20,
        rcstart=(base - timedelta(minutes=30)).isoformat(),
        rcend=(base - timedelta(minutes=90)).isoformat(),
    )

    rows = response.data["query"]["recentchanges"]
    assert [row["title"] for row in rows] == ["MW RC Middle"]


def test_recentchanges_rejects_invalid_rcstart_and_rcend(api_client):
    """A malformed bound is a ``badvalue`` error naming the parameter."""
    bad_start = _query(api_client, rcstart="not-a-date")
    bad_end = _query(api_client, rcend="not-a-date")

    assert bad_start.data["error"]["code"] == "badvalue"
    assert "rcstart" in bad_start.data["error"]["details"]
    assert bad_end.data["error"]["code"] == "badvalue"
    assert "rcend" in bad_end.data["error"]["details"]


def test_recentchanges_hide_categorization(api_client, user):
    """``rchide=categorization`` removes property-only revisions."""
    page = create_page(title="MW RC Categories", main_content="x", author=user).value
    assert page.current_revision is not None
    created_id = page.current_revision.pk
    property_edit = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=created_id,
        properties={
            "schema": 1,
            "titles": {"primary": "MW RC Categories", "aliases": []},
            "redirect": None,
            "categories": ["Category:People"],
            "default_sort_key": "",
            "infobox": {},
        },
    ).value

    rows = _query(api_client, rchide="categorization", rclimit=20).data["query"]["recentchanges"]

    revision_ids = {row.get("revid") for row in rows}
    assert created_id in revision_ids
    assert property_edit.pk not in revision_ids
