"""PageImages parity: representative image selection and API shapes."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.core.services.content import copy_properties
from apps.core.services.pages import edit_page
from apps.core.services.revisions import get_revision_state
from apps.file.models import File
from apps.file.services.description import description_page
from apps.file.services.files import upload_file
from apps.file.services.page_images import representative_image
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _upload(author, name: str, *, content: bytes = b"image-bytes"):
    """Upload one file through the service and return its ``File`` record."""
    return upload_file(
        uploaded_file=SimpleUploadedFile(name, content, content_type="image/png"),
        author=author,
    ).value


def _reader(username: str = "page-image-reader"):
    """Return an account that may read the wiki but has no review rights."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_representative_image_uses_first_resolvable_file(user, settings, tmp_path):
    """The first link in document order that resolves to a live file wins."""
    settings.MEDIA_ROOT = str(tmp_path)
    first = _upload(user, "First.png")
    second = _upload(user, "Second.png")
    page = make_page(
        title="Page Images Order",
        main="[[File:Missing.png]] [[File:Second.png]] [[File:First.png]]",
        author=user,
    )

    image = representative_image(page, user)

    assert image is not None
    assert image.title == "File:Second.png"
    assert image.url == reverse("api-file-inline", kwargs={"file_id": second.pk})
    assert image.width is None and image.height is None
    assert image.url != reverse("api-file-inline", kwargs={"file_id": first.pk})


def test_representative_image_returns_none_without_file_links(user, settings, tmp_path):
    """A page with no file links has no representative image."""
    settings.MEDIA_ROOT = str(tmp_path)
    page = make_page(
        title="Page Images None",
        main="[https://example.com/remote.png A remote image] and [[Other Page]].",
        author=user,
    )

    assert representative_image(page, user) is None


def test_representative_image_skips_deleted_files(user, settings, tmp_path):
    """A deleted file record is not a representative image."""
    settings.MEDIA_ROOT = str(tmp_path)
    file_record = _upload(user, "Deleted.png")
    File.objects.filter(pk=file_record.pk).update(is_deleted=True)
    page = make_page(title="Page Images Deleted", main="[[File:Deleted.png]]", author=user)

    assert representative_image(page, user) is None


def test_representative_image_follows_file_aliases(user, settings, tmp_path):
    """A file alias resolves to the real file title and URL."""
    settings.MEDIA_ROOT = str(tmp_path)
    file_record = _upload(user, "Real Image.png")
    description = description_page(file_record.title)
    assert description is not None and description.current_revision_id is not None
    current_revision = description.current_revision
    assert current_revision is not None
    properties = copy_properties(get_revision_state(current_revision)["properties"].as_json())
    properties["titles"]["aliases"] = ["Alias Image.png"]
    edit_page(
        page_id=description.pk,
        author=user,
        base_revid=description.current_revision_id,
        properties=properties,
    )
    page = make_page(
        title="Page Images Alias",
        main="[[File:Alias Image.png]]",
        author=user,
    )

    image = representative_image(page, user)

    assert image is not None
    assert image.title == "File:Real Image.png"
    assert image.url == reverse("api-file-inline", kwargs={"file_id": file_record.pk})


def test_representative_image_hides_suppressed_page(user, settings, tmp_path):
    """A hidden page yields no image for a caller without review rights."""
    settings.MEDIA_ROOT = str(tmp_path)
    _upload(user, "Hidden.png")
    page = make_page(title="Page Images Hidden", main="[[File:Hidden.png]]", author=user)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])

    assert representative_image(page, _reader()) is None
    visible = representative_image(page, user)
    assert visible is not None and visible.title == "File:Hidden.png"


def test_page_detail_exposes_page_image(user, api_client, settings, tmp_path):
    """REST page detail returns the additive ``page_image`` object."""
    settings.MEDIA_ROOT = str(tmp_path)
    file_record = _upload(user, "Detail.png")
    page = make_page(title="Page Images Detail", main="[[File:Detail.png]]", author=user)

    response = api_client.get(f"/api/v1/pages/{page.pk}/")

    assert response.status_code == 200
    assert response.data["page_image"] == {
        "title": "File:Detail.png",
        "url": reverse("api-file-inline", kwargs={"file_id": file_record.pk}),
    }

    plain = make_page(title="Page Images Detail None", main="No image", author=user)
    no_image = api_client.get(f"/api/v1/pages/{plain.pk}/")
    assert no_image.status_code == 200
    assert no_image.data["page_image"] is None


def test_page_list_keeps_page_image_null(user, api_client, settings, tmp_path):
    """The list stays on its constant query budget and does not compute images."""
    settings.MEDIA_ROOT = str(tmp_path)
    _upload(user, "Listed.png")
    make_page(title="Page Images Listed", main="[[File:Listed.png]]", author=user)

    response = api_client.get("/api/v1/pages/")

    assert response.status_code == 200
    rows = response.data["results"]
    assert rows and all(row["page_image"] is None for row in rows)


def test_mediawiki_pageimages_emits_requested_props(user, api_client, settings, tmp_path):
    """``prop=pageimages`` returns the name and original/thumbnail URLs."""
    settings.MEDIA_ROOT = str(tmp_path)
    file_record = _upload(user, "Adapter.png")
    page = make_page(title="Page Images Adapter", main="[[File:Adapter.png]]", author=user)

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Page Images Adapter",
            "prop": "pageimages",
            "piprop": "name|original|thumbnail",
        },
    )

    assert response.status_code == 200
    payload = response.data["query"]["pages"][str(page.pk)]
    inline = reverse("api-file-inline", kwargs={"file_id": file_record.pk})
    assert payload["pageimage"] == "File:Adapter.png"
    assert payload["original"]["source"] == f"http://testserver{inline}"
    assert payload["thumbnail"]["source"] == f"http://testserver{inline}"

    name_only = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Page Images Adapter",
            "prop": "pageimages",
            "piprop": "name",
        },
    )
    name_payload = name_only.data["query"]["pages"][str(page.pk)]
    assert name_payload["pageimage"] == "File:Adapter.png"
    assert "original" not in name_payload
    assert "thumbnail" not in name_payload


def test_mediawiki_pageimages_absent_without_image(user, api_client):
    """A page with no image omits the ``pageimage`` field."""
    page = make_page(title="Page Images No Adapter", main="No image", author=user)

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "Page Images No Adapter", "prop": "pageimages"},
    )

    assert response.status_code == 200
    payload = response.data["query"]["pages"][str(page.pk)]
    assert "pageimage" not in payload
