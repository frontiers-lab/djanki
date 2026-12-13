"""MediaWiki adapter coverage for change tags and ``action=maniptags``."""

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.core.models.tag import RevisionTag
from apps.core.services.pages import create_page
from apps.special.models import OperationLog
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def test_edit_tags_show_in_revision_properties(api_client):
    """``action=edit`` accepts tags and ``rvprop=tags`` returns them."""
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "MW Tagged", "main": "Before", "content_model": "wikitext"},
        format="json",
    )
    first_revid = created.data["current_revision"]["revid"]

    edited = api_client.post(
        "/api.php",
        {
            "action": "edit",
            "title": "MW Tagged",
            "text": "After",
            "baserevid": first_revid,
            "tags": "rollback|mw-undo",
        },
        format="json",
    )
    assert edited.status_code == 200

    query = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "MW Tagged",
            "prop": "revisions",
            "rvprop": "ids|tags",
            "rvlimit": 2,
        },
    )
    assert query.status_code == 200
    page_payload = next(iter(query.data["query"]["pages"].values()))
    rows = page_payload["revisions"]
    assert rows[0]["tags"] == ["rollback", "mw-undo"]
    assert rows[1]["tags"] == []


def test_recentchanges_emits_and_filters_tags(api_client, user):
    """``list=recentchanges`` emits tags and honours rctag/rchide."""
    tagged = create_page(
        title="MW RC Tagged",
        main_content="body",
        author=user,
        tags=["rollback"],
    ).value
    untagged = create_page(title="MW RC Plain", main_content="body", author=user).value

    response = api_client.get(
        "/api.php",
        {"action": "query", "list": "recentchanges", "rctag": "rollback"},
    )
    assert response.status_code == 200
    revids = [row["revid"] for row in response.data["query"]["recentchanges"]]
    assert tagged.current_revision_id in revids
    assert untagged.current_revision_id not in revids
    assert response.data["query"]["recentchanges"][0]["tags"] == ["rollback"]

    hidden = api_client.get(
        "/api.php",
        {"action": "query", "list": "recentchanges", "rchide": "rollback"},
    )
    hidden_revids = [row["revid"] for row in hidden.data["query"]["recentchanges"]]
    assert tagged.current_revision_id not in hidden_revids
    assert untagged.current_revision_id in hidden_revids


def test_maniptags_adds_and_removes_tags(api_client, user):
    """``action=maniptags`` mutates one revision through the tag service."""
    page = create_page(
        title="MW Manip",
        main_content="body",
        author=user,
        tags=["rollback"],
    ).value
    revision = page.current_revision
    assert revision is not None

    added = api_client.post(
        "/api.php",
        {
            "action": "maniptags",
            "revid": revision.pk,
            "addtags": "mw-replace",
        },
        format="json",
    )
    assert added.status_code == 200
    assert added.data["maniptags"]["tags"] == ["rollback", "mw-replace"]

    removed = api_client.post(
        "/api.php",
        {
            "action": "maniptags",
            "revid": revision.pk,
            "removetags": "rollback",
        },
        format="json",
    )
    assert removed.status_code == 200
    assert removed.data["maniptags"]["tags"] == ["mw-replace"]


def test_maniptags_rejects_unknown_tag_and_requires_permission(api_client, user):
    """Unknown tags are a 400 and a reader without apply rights gets a 403."""
    page = create_page(title="MW Manip Errors", main_content="body", author=user).value
    revision = page.current_revision
    assert revision is not None

    unknown = api_client.post(
        "/api.php",
        {"action": "maniptags", "revid": revision.pk, "addtags": "nope"},
        format="json",
    )
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "badvalue"
    assert unknown.data["error"]["djanki_code"] == "unknown_tag"

    reader = make_user(username="mw-reader")
    reader.groups.add(Group.objects.get(name="suppress"))
    reader_client = APIClient()
    reader_client.force_authenticate(user=reader)
    denied = reader_client.post(
        "/api.php",
        {"action": "maniptags", "revid": revision.pk, "addtags": "rollback"},
        format="json",
    )
    assert denied.status_code == 200
    assert denied.data["error"]["code"] == "permissiondenied"
    assert denied.data["error"]["djanki_code"] == "permission_denied"


def test_maniptags_is_atomic_when_removal_fails(api_client, user):
    """Add and remove run in one transaction: an unknown removal adds nothing."""
    page = create_page(title="MW Manip Atomic", main_content="body", author=user).value
    revision = page.current_revision
    assert revision is not None

    response = api_client.post(
        "/api.php",
        {
            "action": "maniptags",
            "revid": revision.pk,
            "addtags": "mw-replace",
            "removetags": "nope",
        },
        format="json",
    )
    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert response.data["error"]["djanki_code"] == "unknown_tag"
    assert not RevisionTag.objects.filter(revision=revision, tag__name="mw-replace").exists()


def test_lifecycle_and_upload_actions_accept_tags(api_client, user, settings, tmp_path):
    """Delete, undelete, protect and upload record tags on the operation log."""
    settings.MEDIA_ROOT = tmp_path
    created = api_client.post(
        "/api/v1/pages/",
        {"title": "MW Lifecycle", "main": "body", "content_model": "wikitext"},
        format="json",
    )
    page_id = created.data["id"]
    revid = created.data["current_revision"]["revid"]

    protected = api_client.post(
        "/api.php",
        {
            "action": "protect",
            "title": "MW Lifecycle",
            "protections": "edit=autoconfirmed",
            "tags": "rollback",
        },
        format="json",
    )
    assert protected.status_code == 200
    assert OperationLog.objects.get(event="page.protected").details["tags"] == ["rollback"]

    deleted = api_client.post(
        "/api.php",
        {"action": "delete", "title": "MW Lifecycle", "tags": "mw-blank"},
        format="json",
    )
    assert deleted.status_code == 200
    assert OperationLog.objects.get(event="page.deleted").details["tags"] == ["mw-blank"]

    restored = api_client.post(
        "/api.php",
        {"action": "undelete", "title": "MW Lifecycle", "tags": "mw-undo"},
        format="json",
    )
    assert restored.status_code == 200
    assert OperationLog.objects.get(event="page.restored").details["tags"] == ["mw-undo"]

    uploaded = api_client.post(
        "/api.php",
        {
            "action": "upload",
            "filename": "MW Tagged.txt",
            "tags": "mw-replace",
            "file": SimpleUploadedFile("MW Tagged.txt", b"content"),
        },
        format="multipart",
    )
    assert uploaded.status_code == 200
    assert OperationLog.objects.get(event="file.uploaded").details["tags"] == ["mw-replace"]

    moved = api_client.post(
        "/api.php",
        {
            "action": "move",
            "from": "MW Lifecycle",
            "to": "MW Lifecycle Moved",
            "baserevid": revid,
            "tags": "rollback",
        },
        format="json",
    )
    assert moved.status_code == 200
    assert RevisionTag.objects.filter(
        revision_id=moved.data["move"]["newrevid"], tag__name="rollback"
    ).exists()
    assert OperationLog.objects.get(event="page.moved").details["tags"] == ["rollback"]
    assert page_id == moved.data["move"]["pageid"]
