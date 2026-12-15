"""Browser coverage for XML export and import (ADR 0054)."""

from __future__ import annotations

from xml.etree import ElementTree

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.core.models.site import SiteConfig
from apps.special.models import OperationLog
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db
EXPORT_URL = "/special/export/"
IMPORT_URL = "/special/import/"
EXPORT_NAMESPACE = "http://www.mediawiki.org/xml/export-0.10/"


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "xml-ui-reader"):
    """Return an account that may read the wiki but holds no import right."""
    account = make_user(username=username)
    account.groups.add(Group.objects.get(name="user"))
    return account


def _exporter(username: str = "xml-ui-exporter"):
    """Return an account holding the export right (sysop group)."""
    account = make_user(username=username)
    account.groups.add(Group.objects.get(name="sysop"))
    return account


def _xml(*pages: str) -> str:
    """Return a minimal import document containing the supplied page elements."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<mediawiki xmlns="{EXPORT_NAMESPACE}" version="0.10">'
        "<siteinfo><sitename>Test</sitename></siteinfo>"
        f"{''.join(pages)}</mediawiki>"
    )


def _page_xml(title: str, text: str) -> str:
    """Return one importable page element."""
    return (
        f"<page><title>{title}</title><ns>0</ns><id>1</id><revision><id>1</id>"
        "<timestamp>2024-01-01T00:00:00Z</timestamp>"
        "<contributor><username>alice</username></contributor>"
        "<comment>imported</comment><model>wikitext</model><format>text/x-wiki</format>"
        f'<text xml:space="preserve">{text}</text></revision></page>'
    )


def _upload(content: str, name: str = "import.xml") -> SimpleUploadedFile:
    """Return an uploaded XML file containing ``content``."""
    return SimpleUploadedFile(name, content.encode("utf-8"), content_type="application/xml")


def test_export_form_and_streamed_document(user):
    """An export-right holder receives a streamed XML document for a title."""
    page = make_page(title="UI Export", main="export body", author=user)
    reader = _exporter("ui-export-reader")
    client = _login(reader)

    form_response = client.get(EXPORT_URL)
    assert form_response.status_code == 200
    assert "Export pages" in form_response.content.decode()

    response = client.get(EXPORT_URL, {"titles": "UI Export"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/xml")
    assert "attachment" in response["Content-Disposition"]
    root = ElementTree.fromstring(b"".join(response.streaming_content))
    assert root.get("version") == "0.10"
    titles = [element.text for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "title"]
    assert titles == ["UI Export"]
    ids = [element.text for element in root.iter() if element.tag.rsplit("}", 1)[-1] == "id"]
    assert str(page.pk) in ids


def test_export_history_checkbox_controls_revision_count(user):
    """The history checkbox exports every visible revision."""
    page = make_page(title="UI Export History", main="first", author=user)
    make_revision(page, author=user, main="second")
    client = _login(_exporter("ui-export-history-reader"))

    current = client.get(EXPORT_URL, {"titles": "UI Export History"})
    current_root = ElementTree.fromstring(b"".join(current.streaming_content))
    assert (
        len([element for element in current_root.iter() if element.tag.endswith("revision")]) == 1
    )

    full = client.get(EXPORT_URL, {"titles": "UI Export History", "history": "on"})
    full_root = ElementTree.fromstring(b"".join(full.streaming_content))
    assert len([element for element in full_root.iter() if element.tag.endswith("revision")]) == 2


def test_export_is_forbidden_when_anonymous_read_is_off(user):
    """Anonymous clients cannot export when site reading is disabled."""
    make_page(title="UI Export Closed", main="body", author=user)
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(EXPORT_URL, {"titles": "UI Export Closed"})

    assert response.status_code == 403


def test_import_requires_the_import_right(user):
    """A reader without ``core.import_data`` cannot reach the import form."""
    reader = _reader("ui-import-reader")
    client = _login(reader)

    assert client.get(IMPORT_URL).status_code == 403
    response = client.post(
        IMPORT_URL,
        {"file": _upload(_xml(_page_xml("UI Import Denied", "body"))), "conflict": "no_overwrite"},
    )
    assert response.status_code == 403


def test_import_dry_run_previews_without_writing(user):
    """The default dry-run checkbox reports a would-create row and writes nothing."""
    client = _login(user)

    response = client.post(
        IMPORT_URL,
        {
            "file": _upload(_xml(_page_xml("UI Import Dry", "body"))),
            "conflict": "no_overwrite",
            "dry_run": "on",
        },
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "Dry-run preview" in body
    assert "would_create" in body
    assert not _page_exists("UI Import Dry")


def test_import_posts_a_real_run_and_logs_the_operation(user):
    """A real import creates the page and records one ``import.completed`` event."""
    client = _login(user)

    response = client.post(
        IMPORT_URL,
        {
            "file": _upload(_xml(_page_xml("UI Import Real", "imported body"))),
            "conflict": "no_overwrite",
        },
    )

    assert response.status_code == 200
    assert "created" in response.content.decode()
    assert _page_exists("UI Import Real")
    entry = OperationLog.objects.get(event="import.completed")
    assert entry.actor_id == user.pk
    assert entry.target_title == "import.xml"
    assert entry.details["created"] == 1
    assert entry.details["errors"] == 0


def test_import_rejects_malformed_and_unsafe_documents(user):
    """Malformed XML and DOCTYPE documents re-render the form with an error."""
    client = _login(user)

    malformed = client.post(
        IMPORT_URL,
        {"file": _upload("<mediawiki"), "conflict": "no_overwrite", "dry_run": "on"},
    )
    assert malformed.status_code == 400
    assert "Malformed XML" in malformed.content.decode()

    doctype = client.post(
        IMPORT_URL,
        {
            "file": _upload(
                '<?xml version="1.0"?><!DOCTYPE mediawiki [<!ENTITY x "x">]>'
                f'<mediawiki xmlns="{EXPORT_NAMESPACE}" version="0.10">'
                f"{_page_xml('UI Import Entity', '&x;')}</mediawiki>"
            ),
            "conflict": "no_overwrite",
            "dry_run": "on",
        },
    )
    assert doctype.status_code == 400
    assert "DOCTYPE" in doctype.content.decode()
    assert not _page_exists("UI Import Entity")


def test_import_rejects_oversized_uploads_before_reading(user):
    """The form's size guard rejects an upload larger than the service ceiling."""
    client = _login(user)
    oversized = SimpleUploadedFile(
        "big.xml",
        b"x" * (11 * 1024 * 1024),
        content_type="application/xml",
    )

    response = client.post(
        IMPORT_URL,
        {"file": oversized, "conflict": "no_overwrite", "dry_run": "on"},
    )

    assert response.status_code == 400


def _page_exists(title: str) -> bool:
    """Return whether an active page title exists."""
    from apps.core.models.page import Page

    return Page.objects.filter(
        title_bindings__display_title=title,
        title_bindings__released_at__isnull=True,
    ).exists()
