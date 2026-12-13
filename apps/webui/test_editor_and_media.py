"""Browser tests for the editor enhancements and the media viewer.

There is no JavaScript test harness in this project. These tests cover the
server-rendered contract the client code depends on: editor and viewer hooks in
the templates, the media metadata JSON, the plain form POST path that must keep
working without JavaScript, and the collected static assets themselves.
"""

import json
import re

from django.core.management import call_command
from django.test import Client
from django.urls import reverse

from apps.core.services.revisions import get_revision_state
from apps.core.constants import SlotRole
from tests.factories import make_page


def _media_map(body: str) -> dict:
    """Return the media map JSON embedded in a rendered page body."""
    match = re.search(
        r'<script id="djanki-media-map" type="application/json">(.*?)</script>',
        body,
        re.DOTALL,
    )
    assert match is not None, "page did not embed a media map"
    return json.loads(match.group(1))


def test_edit_template_exposes_progressive_editor_hooks(user):
    """The editor renders the highlight, find/replace, template and language hooks."""
    make_page(
        title="Editor Hooks",
        main="== Heading ==",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/edit/Editor_Hooks")
    body = response.content.decode()

    assert response.status_code == 200
    assert "data-editor-form" in body
    assert "data-editor-input" in body
    assert "data-editor-highlight" in body
    assert 'data-editor-language="wikitext"' in body
    assert "data-editor-find" in body
    assert "data-editor-find-open" in body
    assert "data-find-query" in body
    assert "data-find-replacement" in body
    assert "data-find-next" in body
    assert "data-find-prev" in body
    assert "data-find-replace-all" in body
    assert 'data-md="template"' in body
    assert 'method="post"' in body
    assert 'name="main"' in body


def test_edit_template_exposes_template_dialog_hooks(user):
    """The editor renders the insertion dialog and its fetch hooks.

    The dialog is closed and inert without JavaScript; the form POST path is
    unaffected. The client fetches TemplateData and Template-namespace title
    suggestions from the URLs the template exposes.
    """
    make_page(
        title="Template Hooks",
        main="Body text",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/edit/Template_Hooks")
    body = response.content.decode()

    assert response.status_code == 200
    assert "data-template-dialog" in body
    assert 'aria-haspopup="dialog"' in body
    assert 'id="template-dialog"' in body
    assert "data-template-name-input" in body
    assert "data-template-suggestions" in body
    assert "data-template-params" in body
    assert "data-template-recent" in body
    assert "data-template-insert" in body
    assert 'data-template-namespace="10"' in body
    assert reverse("api-search-opensearch") in body
    assert "/api/v1/templates/__TITLE__/templatedata" in body
    # A closed dialog keeps the no-JavaScript editor unchanged.
    assert "<dialog" in body
    assert " open" not in body.split("data-template-dialog")[1].split(">")[0]


def test_edit_form_posts_without_client_script(user):
    """The editor form still saves through the ordinary POST path."""
    page = make_page(title="No Script Save", main="Before", author=user)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/No_Script_Save",
        {"main": "After", "base_revid": page.current_revision_id, "comment": "Plain POST"},
    )

    page.refresh_from_db()
    assert response.status_code == 302
    assert response["Location"] == "/wiki/No%20Script%20Save"
    revision = page.current_revision
    assert revision is not None
    assert get_revision_state(revision)[SlotRole.MAIN].text == "After"


def test_page_embeds_media_metadata_for_uploaded_images(user, settings, tmp_path):
    """A mapped file image renders the lightbox markup and its file links."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    record = upload_file(
        uploaded_file=SimpleUploadedFile("Viewer.png", b"png bytes"),
        author=user,
    ).value
    make_page(
        title="Media Host",
        main="[[File:Viewer.png|thumb|200px|A caption]]",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Media_Host")
    body = response.content.decode()
    inline_url = reverse("api-file-inline", kwargs={"file_id": record.pk})

    assert response.status_code == 200
    assert "data-media-viewer" in body
    assert "data-media-image" in body
    assert "data-media-file-link" in body
    assert "data-media-download" in body
    assert 'id="djanki-media-map"' in body
    assert f'<img src="{inline_url}" alt="A caption" width="200">' in body

    media = _media_map(body)
    assert media[inline_url] == {
        "name": record.title,
        "page": reverse("wiki-page", kwargs={"title": f"File:{record.title}"}),
        "download": reverse("api-file-download", kwargs={"file_id": record.pk}),
    }


def test_image_inside_a_link_keeps_the_link_markup(user):
    """The server keeps an image-inside-link intact for the client to enhance."""
    make_page(
        title="Linked Image",
        main="[![Alt](https://example.com/pic.png)](https://example.com/target)",
        author=user,
        content_model="markdown",
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Linked_Image")
    body = response.content.decode()

    assert response.status_code == 200
    assert (
        '<a href="https://example.com/target"><img src="https://example.com/pic.png" '
        'alt="Alt" /></a>' in body
    )
    assert "data-media-viewer" in body


def test_edit_preview_returns_media_metadata(user, settings, tmp_path):
    """The editor preview JSON carries the same media map as the reading page."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    record = upload_file(
        uploaded_file=SimpleUploadedFile("Preview.png", b"png bytes"),
        author=user,
    ).value
    make_page(title="Preview Host", main="Old body", author=user, content_model="wikitext")
    client = Client()
    client.force_login(user)

    response = client.post(
        reverse("wiki-edit-preview", kwargs={"title": "Preview_Host"}),
        {"main": "[[File:Preview.png]]"},
    )
    payload = response.json()

    assert response.status_code == 200
    inline_url = reverse("api-file-inline", kwargs={"file_id": record.pk})
    assert payload["media"][inline_url]["page"] == reverse(
        "wiki-page", kwargs={"title": f"File:{record.title}"}
    )
    assert f'<img src="{inline_url}" alt="Preview.png">' in payload["html"]


def test_webui_static_assets_collect_and_expose_hooks(settings, tmp_path):
    """collectstatic discovers the JS and CSS that implement the new controls."""
    settings.STATIC_ROOT = str(tmp_path / "static")
    call_command("collectstatic", interactive=False, verbosity=0)

    js_path = tmp_path / "static" / "webui" / "djanki.js"
    css_path = tmp_path / "static" / "webui" / "djanki.css"

    assert js_path.is_file()
    assert css_path.is_file()
    js = js_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8")
    assert "data-editor-highlight" in js
    assert "data-media-viewer" in js
    assert "initHighlighter" in js
    assert "initFind" in js
    assert "data-template-dialog" in js
    assert "djanki.recentTemplates" in js
    assert "showModal" in js
    assert ".template-dialog" in css
    assert ".editor-highlight" in css
    assert ".media-viewer" in css
