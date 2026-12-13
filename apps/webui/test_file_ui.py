"""Browser tests for file versions, version uploads and file management."""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from rest_framework.test import APIClient

from apps.core.models.protection import PageProtection
from apps.core.permissions import can
from apps.file.models import File
from apps.file.services.description import description_page
from apps.file.services.files import upload_file
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _upload(user, title: str, content: bytes, **kwargs) -> File:
    """Upload ``content`` as ``title`` and return the live File row."""
    return upload_file(
        uploaded_file=SimpleUploadedFile(title, content),
        author=user,
        title=title,
        **kwargs,
    ).value


def _reader():
    """Create a signed-in account that may read but holds no moderation rights."""
    reader = make_user(username="file-reader")
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def test_file_page_lists_versions_newest_first_with_current_marker(user, settings, tmp_path):
    """The file page shows bounded versions, newest first, with the current one marked."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "History.txt", b"first", comment="first version")
    first_revision_id = record.current_revision_id
    record = upload_file(
        uploaded_file=SimpleUploadedFile("History.txt", b"second"),
        author=user,
        title=record.title,
        base_revision=record.current_revision_id,
        comment="second version",
    ).value

    client = Client()
    client.force_login(user)
    response = client.get("/wiki/File:History.txt")
    body = response.content.decode()

    assert response.status_code == 200
    assert "File versions" in body
    assert body.index("chip chip--success") < body.index("second version")
    assert body.index("second version") < body.index("first version")
    assert (
        reverse(
            "api-file-revision-download",
            kwargs={"file_id": record.pk, "revision_id": first_revision_id},
        )
        in body
    )


def test_upload_new_version_form_prefills_base_revision(user, settings, tmp_path):
    """Opening the upload form for a file carries the displayed revision id."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Versioned.txt", b"one")
    client = Client()
    client.force_login(user)

    response = client.get("/upload/", {"title": "File:Versioned.txt"})
    body = response.content.decode()

    assert response.status_code == 200
    assert "Upload a new version" in body
    assert 'name="base_revision"' in body
    assert f'value="{record.current_revision_id}"' in body


def test_upload_new_version_succeeds_with_current_base_revision(user, settings, tmp_path):
    """Submitting the prefilled base revision creates the next upload version."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Next.txt", b"one")
    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {
            "file": SimpleUploadedFile("Next.txt", b"two"),
            "title": "Next.txt",
            "base_revision": record.current_revision_id,
            "comment": "replacement",
        },
    )

    assert response.status_code == 302
    record.refresh_from_db()
    assert record.revision_count == 2
    assert record.current_revision is not None
    assert record.current_revision.comment == "replacement"


def test_stale_base_revision_rejects_version_upload_with_409(user, settings, tmp_path):
    """A stale base revision re-renders with 409 and keeps the posted file metadata."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Stale.txt", b"one")
    stale_revision_id = record.current_revision_id
    record = upload_file(
        uploaded_file=SimpleUploadedFile("Stale.txt", b"two"),
        author=user,
        title=record.title,
        base_revision=stale_revision_id,
        comment="second",
    ).value
    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {
            "file": SimpleUploadedFile("posted-stale.txt", b"three"),
            "title": record.title,
            "base_revision": stale_revision_id,
        },
    )

    assert response.status_code == 409
    body = response.content.decode()
    assert "posted-stale.txt" in body
    record.refresh_from_db()
    assert record.revision_count == 2


def test_file_delete_hides_versions_from_readers_but_not_moderators(user, settings, tmp_path):
    """Deleting a file 404s for readers while privileged callers inspect and restore it."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Visible.txt", b"secret", comment="first version", description="hidden")
    page = description_page(record.title)
    assert page is not None
    assert page.current_revision_id is not None
    base_revid = page.current_revision_id
    revision_id = record.current_revision_id
    assert revision_id is not None
    moderator = Client()
    moderator.force_login(user)

    deleted = moderator.post(
        "/delete/File:Visible.txt",
        {"base_revid": base_revid, "reason": "cleanup"},
    )

    assert deleted.status_code == 302
    record.refresh_from_db()
    page.refresh_from_db()
    assert record.is_deleted is True
    assert page.is_deleted is True

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    assert reader_client.get("/wiki/File:Visible.txt").status_code == 404

    inspected = moderator.get("/wiki/File:Visible.txt")
    body = inspected.content.decode()
    restored_url = reverse("wiki-undelete", kwargs={"title": "File:Visible.txt"})
    assert inspected.status_code == 200
    assert "This file has been deleted" in body
    assert "first version" in body
    assert restored_url in body

    reader_api = APIClient()
    reader_api.force_authenticate(user=reader)
    assert (
        reader_api.get(f"/api/v1/files/{record.pk}/revisions/{revision_id}/download").status_code
        == 404
    )
    moderator_api = APIClient()
    moderator_api.force_authenticate(user=user)
    download = moderator_api.get(f"/api/v1/files/{record.pk}/revisions/{revision_id}/download")
    assert download.status_code == 200
    assert b"".join(cast(Any, download).streaming_content) == b"secret"

    restored = moderator.post(
        "/undelete/File:Visible.txt",
        {"base_revid": base_revid, "reason": "back"},
    )

    assert restored.status_code == 302
    record.refresh_from_db()
    page.refresh_from_db()
    assert record.is_deleted is False
    assert page.is_deleted is False
    assert moderator.get("/wiki/File:Visible.txt").status_code == 200


def test_file_actions_require_permission_and_protect_the_description_page(
    user, plain_user, settings, tmp_path
):
    """Accounts without rights cannot delete, protect or move files."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Guarded.txt", b"body", description="guarded")
    page = description_page(record.title)
    assert page is not None
    assert page.current_revision_id is not None
    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)

    assert reader_client.get("/delete/File:Guarded.txt").status_code == 403
    assert reader_client.get("/protect/File:Guarded.txt").status_code == 403
    plain_client = Client()
    plain_client.force_login(plain_user)
    assert plain_client.get("/move/File:Guarded.txt").status_code == 403

    moderator = Client()
    moderator.force_login(user)
    protected = moderator.post(
        "/protect/File:Guarded.txt",
        {
            "base_revid": page.current_revision_id,
            "edit_level": "sysop",
            "move_level": "open",
            "create_level": "open",
            "reason": "edit war",
        },
    )

    assert protected.status_code == 302
    page.refresh_from_db()
    assert PageProtection.objects.filter(
        page=page, action="edit", level="sysop", expires_at__isnull=True
    ).exists()
    assert can(reader, "edit", page) is False


def test_file_move_form_renames_file_and_description_page(user, settings, tmp_path):
    """The browser move form calls the file service, leaving a redirect behind."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Move Old.txt", b"body", description="move me")
    assert description_page(record.title) is not None
    client = Client()
    client.force_login(user)

    response = client.post(
        "/move/File:Move_Old.txt",
        {"new_title": "Move New.txt", "reason": "rename"},
    )

    assert response.status_code == 302
    record.refresh_from_db()
    assert record.title == "Move New.txt"
    assert description_page("Move New.txt") is not None


def test_plain_upload_still_creates_a_file(user, settings, tmp_path):
    """A plain upload still creates a file and redirects to its page."""
    settings.MEDIA_ROOT = str(tmp_path)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {"file": SimpleUploadedFile("Plain.txt", b"plain"), "title": "Plain.txt"},
    )

    assert response.status_code == 302
    assert File.objects.filter(title="Plain.txt", is_deleted=False).exists()
