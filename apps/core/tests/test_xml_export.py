"""Tests for MediaWiki XML export (ADR 0054)."""

from __future__ import annotations

from xml.etree import ElementTree

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission

from apps.core.exceptions import PermissionDenied
from apps.core.models.site import SiteConfig
from apps.core.services.pages import delete_page, suppress_revision
from apps.core.services.xml_export import (
    MAX_EXPORT_LIMIT,
    export_xml,
    select_export_pages,
)
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db

XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
XML_SPACE = f"{{{XML_NAMESPACE}}}space"
XML_LANG = f"{{{XML_NAMESPACE}}}lang"
EXPORT_NAMESPACE = "http://www.mediawiki.org/xml/export-0.10/"


def _local(tag: object) -> str:
    """Return an element's local name without its namespace."""
    return str(tag).rsplit("}", 1)[-1]


def _elements(root, name: str) -> list:
    """Return every descendant of ``root`` with the given local name."""
    return [element for element in root.iter() if _local(element.tag) == name]


def _first(root, name: str):
    """Return the first descendant with the given local name."""
    elements = _elements(root, name)
    assert elements, f"missing <{name}>"
    return elements[0]


def _reader(username: str = "xml-reader"):
    """Return an exporter that may read but holds no suppression-review rights."""
    account = make_user(username=username)
    account.groups.add(Group.objects.get(name="user"))
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="export_data")
    )
    return account


def _select(user, **kwargs):
    """Select pages for export with the test defaults."""
    kwargs.setdefault("namespace", 0)
    return select_export_pages(user=user, **kwargs)


def test_export_current_revision_has_mediawiki_shape_and_escapes_text(user):
    """The document, page, revision and text elements match the MediaWiki shape."""
    main = "Text <tag> & \"quotes\" 'single' end"
    page = make_page(title="Export & Test", main=main, author=user)
    selection = _select(user, titles=["Export & Test"])

    document = export_xml(selection=selection, user=user, base_url="https://wiki.test/")
    root = ElementTree.fromstring(document)

    assert _local(root.tag) == "mediawiki"
    assert root.tag == f"{{{EXPORT_NAMESPACE}}}mediawiki"
    assert root.get("version") == "0.10"
    assert root.get(XML_LANG) == "en"
    assert _first(root, "sitename").text == "Djanki"
    assert _first(root, "base").text == "https://wiki.test/"
    assert _first(root, "generator").text.startswith("Djanki")
    assert _first(root, "case").text == "first-letter"

    pages = _elements(root, "page")
    assert len(pages) == 1
    exported_page = pages[0]
    assert _first(exported_page, "title").text == "Export & Test"
    assert _first(exported_page, "ns").text == "0"
    assert _first(exported_page, "id").text == str(page.pk)

    revisions = _elements(exported_page, "revision")
    assert len(revisions) == 1
    revision = revisions[0]
    assert _elements(revision, "id")[0].text == str(page.current_revision_id)
    assert _elements(revision, "username")[0].text == user.username
    assert _first(revision, "comment").text in (None, "")
    assert _first(revision, "model").text == "wikitext"
    assert _first(revision, "format").text == "text/x-wiki"
    text = _first(revision, "text")
    assert text.text == main
    assert text.get("bytes") == str(len(main.encode("utf-8")))
    assert text.get(XML_SPACE) == "preserve"

    # Escaping is applied to the literal serialization, not only after parsing.
    assert "&lt;tag&gt;" in document
    assert "&amp;" in document
    assert "<tag>" not in document


def test_export_history_includes_visible_revisions_oldest_first(user):
    """History mode exports every visible revision and hides suppressed rows."""
    page = make_page(title="Export History", main="first", author=user, content_model="wikitext")
    second = make_revision(page, author=user, main="second")
    make_revision(page, author=user, main="third")
    suppress_revision(revision_id=second.pk, author=user, suppressed=True)

    reader = _reader("xml-history-reader")
    document = export_xml(
        selection=_select(reader, titles=["Export History"]),
        user=reader,
        history=True,
    )
    root = ElementTree.fromstring(document)
    texts = [element.text for element in _elements(root, "text")]
    assert texts == ["first", "third"]

    current_only = export_xml(
        selection=_select(reader, titles=["Export History"]),
        user=reader,
        history=False,
    )
    current_root = ElementTree.fromstring(current_only)
    assert [element.text for element in _elements(current_root, "text")] == ["third"]

    # A caller who may review suppression sees the hidden revision.
    reviewer_document = export_xml(
        selection=_select(user, titles=["Export History"]),
        user=user,
        history=True,
    )
    reviewer_root = ElementTree.fromstring(reviewer_document)
    assert [element.text for element in _elements(reviewer_root, "text")] == [
        "first",
        "second",
        "third",
    ]


def test_export_omits_pages_the_caller_may_not_read(user):
    """A suppressed current revision makes the page invisible to ordinary readers."""
    page = make_page(title="Export Suppressed", main="hidden", author=user)
    assert page.current_revision_id is not None
    suppress_revision(revision_id=page.current_revision_id, author=user, suppressed=True)

    reader = _reader("xml-suppressed-reader")
    assert _select(reader, titles=["Export Suppressed"]).pages == ()
    reader_document = export_xml(
        selection=_select(reader, titles=["Export Suppressed"]),
        user=reader,
    )
    assert "<page>" not in reader_document

    assert len(_select(user, titles=["Export Suppressed"]).pages) == 1


def test_export_prefix_namespace_filter_and_bounded_limit(user):
    """Prefix matching is case-insensitive, namespace-scoped and clamped."""
    alpha = make_page(title="Export Alpha", author=user)
    beta = make_page(title="Export Beta", author=user)
    gamma = make_page(title="Export Gamma", namespace=1, author=user)

    main_namespace = _select(user, prefix="export", namespace=0)
    assert {page.pk for page in main_namespace.pages} == {alpha.pk, beta.pk}
    assert main_namespace.truncated is False

    other_namespace = _select(user, prefix="EXPORT", namespace=1)
    assert {page.pk for page in other_namespace.pages} == {gamma.pk}

    bounded = _select(user, prefix="export", namespace=0, limit=1)
    assert len(bounded.pages) == 1
    assert bounded.truncated is True

    clamped = _select(user, prefix="export", namespace=0, limit=9999)
    # The limit is clamped rather than rejected, so both main-namespace pages fit.
    assert len(clamped.pages) == 2
    assert MAX_EXPORT_LIMIT == 1000


def test_export_selection_skips_deleted_pages_and_unknown_titles(user):
    """Deleted pages have no active binding, and unknown titles are ignored."""
    page = make_page(title="Export Deleted", author=user)
    assert page.current_revision_id is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision_id)

    selection = _select(user, titles=["Export Deleted", "No Such Export Page"])
    assert selection.pages == ()


def test_export_requires_read_permission():
    """Anonymous export is denied when anonymous reading is switched off."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    with pytest.raises(PermissionDenied):
        select_export_pages(user=AnonymousUser(), titles=["Anything"])


def test_export_model_format_and_contributor_ip(user):
    """Content models map to MediaWiki formats and anonymous revisions keep an IP."""
    plain = make_page(
        title="Export Plain",
        main="plain text",
        author=user,
        content_model="text",
    )
    revision = plain.current_revision
    assert revision is not None
    revision.author = None
    revision.author_name = ""
    revision.author_ip = "203.0.113.10"
    revision.save(update_fields=["author", "author_name", "author_ip"])

    document = export_xml(selection=_select(user, titles=["Export Plain"]), user=user)
    root = ElementTree.fromstring(document)
    assert _first(root, "format").text == "text/plain"
    assert _elements(root, "ip")[0].text == "203.0.113.10"
