"""Browser UI coverage for change tags."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.core.models.revision import Revision
from apps.core.models.tag import RevisionTag
from apps.core.services.pages import create_page
from apps.special.models import OperationLog

pytestmark = pytest.mark.django_db


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def test_edit_form_applies_tags_and_history_shows_chips(user):
    """The editor accepts comma-separated tags and history renders them."""
    page = create_page(title="Web Tagged", main_content="one", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    client = _login(user)

    response = client.post(
        reverse("wiki-edit", kwargs={"title": "Web Tagged"}),
        {
            "base_revid": base_revid,
            "main": "two",
            "comment": "tag it",
            "minor": "",
            "tags": "rollback, mw-undo",
        },
    )
    assert response.status_code == 302

    revision = page.revisions.order_by("-page_rev_number").first()
    assert revision is not None
    assert sorted(
        RevisionTag.objects.filter(revision=revision).values_list("tag__name", flat=True)
    ) == [
        "mw-undo",
        "rollback",
    ]

    history = client.get(reverse("wiki-history", kwargs={"title": "Web Tagged"}))
    body = history.content.decode()
    assert "?tag=rollback" in body
    assert "mw-undo" in body


def test_create_form_applies_tags(user):
    """The missing-page editor creates the first revision with tags."""
    client = _login(user)

    response = client.post(
        reverse("wiki-edit", kwargs={"title": "Web New Tagged"}),
        {"base_revid": "0", "main": "body", "comment": "new", "tags": "mw-replace"},
    )
    assert response.status_code == 302

    from apps.core.models.page import Page

    page = Page.objects.get(title_bindings__display_title="Web New Tagged")
    revision = page.current_revision
    assert revision is not None
    assert list(
        RevisionTag.objects.filter(revision=revision).values_list("tag__name", flat=True)
    ) == ["mw-replace"]


def test_unknown_or_inactive_tag_is_rejected_without_a_revision(user):
    """An invalid browser tag re-renders the form with an error and no write."""
    page = create_page(title="Web Bad Tag", main_content="one", author=user).value
    base_revid = page.current_revision_id
    client = _login(user)

    response = client.post(
        reverse("wiki-edit", kwargs={"title": "Web Bad Tag"}),
        {"base_revid": base_revid, "main": "two", "comment": "", "tags": "no-such-tag"},
    )
    assert response.status_code == 400
    assert "Unknown change tag" in response.content.decode()
    assert Revision.objects.filter(page=page).count() == 1


def test_recent_changes_filters_and_emits_tag_chips(user):
    """``?tag=`` filters recent changes and each row carries its tags."""
    create_page(title="Web RC Tagged", main_content="body", author=user, tags=["rollback"])
    create_page(title="Web RC Plain", main_content="body", author=user)
    client = _login(user)

    form = client.get(reverse("wiki-recent-changes"))
    assert 'name="tag"' in form.content.decode()

    filtered = client.get(reverse("wiki-recent-changes"), {"tag": "rollback"})
    body = filtered.content.decode()
    assert "Web RC Tagged" in body
    assert "Web RC Plain" not in body
    assert "?tag=rollback" in body


def test_upload_form_records_tags(user, settings, tmp_path):
    """The upload form passes tags to the upload service and operation log."""
    settings.MEDIA_ROOT = tmp_path
    client = _login(user)

    response = client.post(
        reverse("wiki-upload"),
        {
            "file": SimpleUploadedFile("Web Tagged.txt", b"content"),
            "comment": "upload",
            "tags": "mw-replace",
        },
    )
    assert response.status_code == 302
    assert OperationLog.objects.get(event="file.uploaded").details["tags"] == ["mw-replace"]
