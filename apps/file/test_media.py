"""Tests for optional image metadata, thumbnails and media playback."""

from __future__ import annotations

from io import BytesIO

import pytest

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from apps.api.serializers.files import FileSerializer
from apps.core.models.site import SiteConfig
from apps.core.services.pages import create_page
from apps.file.models import File
from apps.file.services import media as media_service
from apps.file.services.files import upload_file
from apps.file.services.media import (
    is_inline_media,
    is_playable_audio,
    is_playable_video,
    is_raster_image,
)
from apps.file.services.thumbnails import (
    THUMBNAIL_WIDTHS,
    thumbnail,
    thumbnail_url,
    thumbnail_width_allowed,
)
from apps.parser.engine import RegexWikitextParser

pytestmark = pytest.mark.django_db


def _pillow_image(size: tuple[int, int], color: str = "red", *, exif: bool = False) -> bytes:
    """Return encoded PNG/JPEG bytes, skipping the test when Pillow is absent."""
    image_module = pytest.importorskip("PIL.Image")
    buffer = BytesIO()
    image = image_module.new("RGB", size, color)
    if exif:
        metadata = image_module.Exif()
        metadata[0x010E] = "A media description"
        image.save(buffer, format="JPEG", exif=metadata)
    else:
        image.save(buffer, format="PNG")
    return buffer.getvalue()


def _upload(author, name: str, content: bytes, *, content_type: str | None = None) -> File:
    """Upload one file through the service and return its record."""
    return upload_file(
        uploaded_file=SimpleUploadedFile(
            name,
            content,
            content_type=content_type or "application/octet-stream",
        ),
        author=author,
    ).value


def test_upload_extracts_dimensions_and_bounded_exif(user, settings, tmp_path):
    """An install with Pillow stores pixel dimensions and bounded EXIF text."""
    settings.MEDIA_ROOT = str(tmp_path)
    data = _pillow_image((80, 40), exif=True)

    record = _upload(user, "Metadata.jpg", data, content_type="image/jpeg")

    assert record.width == 80
    assert record.height == 40
    assert "A media description" in record.exif
    assert len(record.exif) <= media_service.EXIF_MAX_CHARS
    revision = record.current_revision
    assert revision is not None
    assert revision.width == 80 and revision.height == 40
    serialized = FileSerializer(record).data
    assert serialized["width"] == 80 and serialized["height"] == 40


def test_upload_succeeds_when_metadata_extraction_fails(user, settings, tmp_path):
    """Unreadable image bytes never fail an upload; metadata stays empty."""
    settings.MEDIA_ROOT = str(tmp_path)

    record = _upload(user, "Broken.png", b"not an image", content_type="image/png")

    assert record.title == "Broken.png"
    assert record.width is None and record.height is None
    assert record.exif == ""


def test_upload_succeeds_without_pillow(user, settings, tmp_path, monkeypatch):
    """A process without Pillow stores the upload with empty optional metadata."""
    settings.MEDIA_ROOT = str(tmp_path)
    monkeypatch.setattr(media_service, "pillow_available", lambda: False)

    record = _upload(user, "No Pillow.png", b"png bytes", content_type="image/png")

    assert record.width is None and record.height is None
    assert record.exif == ""
    assert default_storage.exists(record.storage_key)


def test_thumbnail_generates_and_reuses_a_content_addressed_cache(user, settings, tmp_path):
    """A thumbnail is generated once and reused for the same content and width."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Large.png", _pillow_image((800, 400)))
    expected_key = f"thumbnails/{record.sha1}-240.png"

    first = thumbnail(record, 240)
    second = thumbnail(record, 240)

    assert first == expected_key
    assert second == expected_key
    assert default_storage.exists(expected_key)
    from PIL import Image

    with default_storage.open(expected_key, "rb") as cached:
        with Image.open(cached) as image:
            assert image.size == (240, 120)


def test_thumbnail_rejects_unknown_widths_and_non_raster_types(user, settings, tmp_path):
    """Only allowlisted widths and raster images get thumbnail URLs."""
    settings.MEDIA_ROOT = str(tmp_path)
    image = _upload(user, "Allowed.png", _pillow_image((800, 400)))
    text = _upload(user, "Notes.txt", b"hello")

    assert thumbnail_width_allowed(240)
    assert not thumbnail_width_allowed(123)
    assert thumbnail(image, 123) is None
    assert thumbnail_url(image, 123) is None
    assert thumbnail_url(text, 240) is None
    assert thumbnail(text, 240) is None


def test_thumbnail_url_falls_back_without_pillow(user, settings, tmp_path, monkeypatch):
    """Without Pillow the renderer keeps the original inline URL."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Fallback.png", _pillow_image((800, 400)))
    monkeypatch.setattr(media_service, "pillow_available", lambda: False)

    assert thumbnail_url(record, 240) is None


def test_thumbnail_view_serves_allowlisted_raster_with_permissions(user, settings, tmp_path):
    """The endpoint serves read-authorized raster thumbnails and rejects misuse."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Served.png", _pillow_image((800, 400)))
    client = Client()
    client.force_login(user)

    response = client.get(reverse("file-thumbnail", kwargs={"file_id": record.pk, "width": 240}))

    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert response["Cache-Control"].startswith("private")
    # django-stubs does not type the test client's streaming response attribute.
    payload = b"".join(response.streaming_content)  # type: ignore[attr-defined]
    from PIL import Image

    with Image.open(BytesIO(payload)) as image:
        assert image.size == (240, 120)

    bad_width = client.get(reverse("file-thumbnail", kwargs={"file_id": record.pk, "width": 123}))
    assert bad_width.status_code == 404

    text = _upload(user, "Text.txt", b"not an image")
    non_raster = client.get(reverse("file-thumbnail", kwargs={"file_id": text.pk, "width": 240}))
    assert non_raster.status_code == 404

    missing = client.get(reverse("file-thumbnail", kwargs={"file_id": 999999, "width": 240}))
    assert missing.status_code == 404


def test_thumbnail_view_hides_files_when_anonymous_read_is_closed(user, settings, tmp_path):
    """A closed-read site returns 403 rather than the thumbnail bytes."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Private.png", _pillow_image((800, 400)))
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(reverse("file-thumbnail", kwargs={"file_id": record.pk, "width": 240}))

    assert response.status_code == 403


def test_renderer_uses_thumbnail_url_for_numeric_widths():
    """A numeric width prefers the resolved thumbnail URL over the original."""
    engine = RegexWikitextParser()
    images = {"Photo.png": "/api/v1/files/1/inline/"}
    thumbnails = {"Photo.png": {"240": "/media/thumb/1/240/"}}

    rendered = engine.render_html(
        "[[File:Photo.png|thumb|240px|A caption]]",
        image_map=images,
        thumbnail_map=thumbnails,
    )

    assert rendered == (
        '<p><figure><img src="/media/thumb/1/240/" alt="A caption" width="240">'
        "<figcaption>A caption</figcaption></figure></p>"
    )
    fallback = engine.render_html("[[File:Photo.png|240px]]", image_map=images)
    assert '<img src="/api/v1/files/1/inline/" alt="Photo.png" width="240">' in fallback


def test_renderer_emits_audio_and_video_controls():
    """Mapped audio and video file links render controls with escaped fallback text."""
    engine = RegexWikitextParser()
    images = {
        "Song.mp3": "/api/v1/files/1/inline/",
        "Clip.mp4": "/api/v1/files/2/inline/",
    }
    media = {"Song.mp3": "audio/mpeg", "Clip.mp4": "video/mp4"}

    audio = engine.render_html("[[File:Song.mp3]]", image_map=images, media_map=media)
    video = engine.render_html("[[File:Clip.mp4]]", image_map=images, media_map=media)

    assert audio == ('<p><audio controls src="/api/v1/files/1/inline/">Song.mp3</audio></p>')
    assert video == ('<p><video controls src="/api/v1/files/2/inline/">Clip.mp4</video></p>')


def test_page_renders_scaled_image_thumb(user, settings, tmp_path, monkeypatch):
    """The reading path threads resolved thumbnails into the renderer."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Scaled.png", b"png bytes")
    monkeypatch.setattr(
        "apps.file.services.files.thumbnail_url",
        lambda file_record, width: reverse(
            "file-thumbnail", kwargs={"file_id": file_record.pk, "width": width}
        ),
    )
    create_page(
        title="Scaled Host",
        main_content="[[File:Scaled.png|240px]]",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Scaled_Host")
    body = response.content.decode()

    assert response.status_code == 200
    thumb_url = reverse("file-thumbnail", kwargs={"file_id": record.pk, "width": 240})
    assert f'<img src="{thumb_url}" alt="Scaled.png" width="240">' in body


def test_file_page_and_wikitext_render_audio_playback(user, settings, tmp_path):
    """File pages and file links expose an audio player for allowlisted types."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Tune.mp3", b"fake audio bytes")
    assert record.mime_type == "audio/mpeg"
    client = Client()
    client.force_login(user)
    inline_url = reverse("api-file-inline", kwargs={"file_id": record.pk})

    file_page = client.get(reverse("wiki-page", kwargs={"title": "File:Tune.mp3"}))
    assert file_page.status_code == 200
    assert f'<audio controls preload="metadata" src="{inline_url}"></audio>' in (
        file_page.content.decode()
    )

    create_page(
        title="Audio Host",
        main_content="[[File:Tune.mp3]]",
        author=user,
        content_model="wikitext",
    )
    host = client.get("/wiki/Audio_Host")
    assert host.status_code == 200
    assert f'<audio controls src="{inline_url}">Tune.mp3</audio>' in host.content.decode()


def test_missing_media_never_breaks_rendering(user):
    """A broken file link still renders a File-page link without a server error."""
    create_page(
        title="Missing Media Host",
        main_content="[[File:Absent.png|240px]] and [[File:Absent.mp3]]",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Missing_Media_Host")

    assert response.status_code == 200
    assert "Absent.png" in response.content.decode()
    assert "Absent.mp3" in response.content.decode()


def test_mime_classification_allowlists():
    """The media service exposes small, explicit allowlists."""
    assert is_raster_image("image/png")
    assert not is_raster_image("image/svg+xml")
    assert is_playable_audio("audio/ogg")
    assert is_playable_video("video/webm")
    assert is_inline_media("video/mp4")
    assert not is_inline_media("application/pdf")
    assert 240 in THUMBNAIL_WIDTHS
