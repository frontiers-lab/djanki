"""Tests for restricted MediaWiki XML import (ADR 0054)."""

from __future__ import annotations

from xml.sax.saxutils import escape

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from apps.core.exceptions import ImportValidationError, PermissionDenied
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.services import xml_import
from apps.core.services.pages import delete_page
from apps.core.services.xml_export import export_xml, select_export_pages
from apps.core.services.xml_import import (
    STATUS_CREATED,
    STATUS_ERROR,
    STATUS_SKIPPED,
    STATUS_UPDATED,
    STATUS_WOULD_CREATE,
    import_xml,
    parse_export,
)
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db

User = get_user_model()
EXPORT_NAMESPACE = "http://www.mediawiki.org/xml/export-0.10/"


def _revision_xml(
    text: str,
    *,
    model: str = "wikitext",
    comment: str = "",
    timestamp: str | None = None,
    username: str = "",
    ip: str | None = None,
) -> str:
    """Return one ``<revision>`` element in the accepted subset."""
    contributor = ""
    if username:
        contributor += f"<username>{escape(username)}</username>"
    if ip:
        contributor += f"<ip>{escape(ip)}</ip>"
    contributor_xml = f"<contributor>{contributor}</contributor>" if contributor else ""
    timestamp_xml = f"<timestamp>{escape(timestamp)}</timestamp>" if timestamp else ""
    return (
        "<revision><id>1</id>"
        f"{timestamp_xml}{contributor_xml}"
        f"<comment>{escape(comment)}</comment>"
        f"<model>{escape(model)}</model><format>text/x-wiki</format>"
        f'<text xml:space="preserve">{escape(text)}</text></revision>'
    )


def _page_xml(title: str, revisions: list[str], *, namespace: int = 0) -> str:
    """Return one ``<page>`` element containing the supplied revisions."""
    return (
        f"<page><title>{escape(title)}</title><ns>{namespace}</ns><id>1</id>"
        f"{''.join(revisions)}</page>"
    )


def _document(*pages: str, version: str = "0.10") -> str:
    """Return a complete export document around the supplied pages."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<mediawiki xmlns="{EXPORT_NAMESPACE}" version="{version}">'
        "<siteinfo><sitename>Test</sitename></siteinfo>"
        f"{''.join(pages)}</mediawiki>"
    )


def _active_page(namespace: int, title: str) -> Page:
    """Return the page that currently owns an active title."""
    binding = TitleBinding.objects.select_related("page").get(
        namespace=namespace,
        normalized_title=title.casefold(),
        released_at__isnull=True,
    )
    return binding.page


def test_round_trip_imports_latest_revision_metadata_and_contributor(user):
    """An exported page imports as a new page with the latest revision's metadata."""
    page = make_page(
        title="Import Round Trip",
        main="first text",
        author=user,
        content_model="wikitext",
    )
    make_revision(page, author=user, main="new text", comment="final edit")
    page.refresh_from_db()
    original_revision = page.current_revision
    assert original_revision is not None
    original_created = original_revision.created_at

    document = export_xml(
        selection=select_export_pages(user=user, titles=["Import Round Trip"]),
        user=user,
        history=True,
        base_url="https://wiki.test/",
    )
    assert page.current_revision_id is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision_id)

    importer = make_user(username="xml-importer", superuser=True)
    result = import_xml(data=document, performer=importer, conflict="no_overwrite")

    assert result.created_count == 1
    assert result.error_count == 0
    created_id = result.pages[0].page_id
    assert created_id is not None
    imported = Page.objects.get(pk=created_id)
    assert imported.pk != page.pk
    assert imported.primary_title == "Import Round Trip"
    assert imported.revision_count == 1
    revision = imported.current_revision
    assert revision is not None
    assert revision.comment == "final edit"
    assert revision.author_id == user.pk
    assert revision.created_at == original_created.replace(microsecond=0)
    assert imported.latest_slots["main"].text == "new text"


def test_import_selects_latest_revision_by_timestamp_not_document_order(user):
    """The revision with the greatest timestamp wins regardless of element order."""
    document = _document(
        _page_xml(
            "Import Latest",
            [
                _revision_xml("older", timestamp="2024-01-01T00:00:00Z", comment="old"),
                _revision_xml("newest", timestamp="2024-01-03T00:00:00Z", comment="new"),
                _revision_xml("middle", timestamp="2024-01-02T00:00:00Z", comment="mid"),
            ],
        )
    )

    parsed = parse_export(document)
    assert parsed.pages[0].revision is not None
    assert parsed.pages[0].revision.text == "newest"

    importer = make_user(username="latest-importer", superuser=True)
    result = import_xml(data=document, performer=importer, dry_run=False)

    assert result.created_count == 1
    created_id = result.pages[0].page_id
    assert created_id is not None
    imported = Page.objects.get(pk=created_id)
    assert imported.latest_slots["main"].text == "newest"
    assert imported.current_revision is not None
    assert imported.current_revision.comment == "new"


def test_conflict_policy_skips_or_overwrites_existing_pages(user):
    """``no_overwrite``/``createonly`` skip, and ``overwrite`` adds a revision."""
    page = make_page(
        title="Import Conflict",
        main="old",
        author=user,
        content_model="wikitext",
    )
    document = _document(_page_xml("Import Conflict", [_revision_xml("new")]))
    importer = make_user(username="conflict-importer", superuser=True)

    skipped = import_xml(data=document, performer=importer, conflict="no_overwrite")
    assert skipped.skipped_count == 1
    assert skipped.pages[0].status == STATUS_SKIPPED
    page.refresh_from_db()
    assert page.revision_count == 1
    assert page.latest_slots["main"].text == "old"

    aliased = import_xml(data=document, performer=importer, conflict="createonly")
    assert aliased.skipped_count == 1
    page.refresh_from_db()
    assert page.revision_count == 1

    overwritten = import_xml(data=document, performer=importer, conflict="overwrite")
    assert overwritten.updated_count == 1
    assert overwritten.pages[0].status == STATUS_UPDATED
    page.refresh_from_db()
    assert page.revision_count == 2
    assert page.latest_slots["main"].text == "new"


def test_assign_free_titles_creates_an_imported_variant(user):
    """A taken title receives a deterministic free variant instead of being skipped."""
    existing = make_page(
        title="Import Free",
        main="original",
        author=user,
        content_model="wikitext",
    )
    document = _document(_page_xml("Import Free", [_revision_xml("imported body")]))
    importer = make_user(username="free-title-importer", superuser=True)

    result = import_xml(
        data=document,
        performer=importer,
        conflict="no_overwrite",
        assign_free_titles=True,
    )

    assert result.created_count == 1
    assert result.pages[0].title == "Import Free (imported)"
    imported = _active_page(0, "import free (imported)")
    assert imported.pk != existing.pk
    assert imported.latest_slots["main"].text == "imported body"
    existing.refresh_from_db()
    assert existing.latest_slots["main"].text == "original"


def test_duplicate_titles_in_one_document_are_skipped_after_the_first(user):
    """The second page with the same title is reported, not silently overwritten."""
    document = _document(
        _page_xml("Import Duplicate", [_revision_xml("first")]),
        _page_xml("Import Duplicate", [_revision_xml("second")]),
    )
    importer = make_user(username="duplicate-importer", superuser=True)

    result = import_xml(data=document, performer=importer, conflict="overwrite")

    assert result.created_count == 1
    assert result.skipped_count == 1
    assert result.pages[1].status == STATUS_SKIPPED
    assert "more than once" in result.pages[1].message
    assert _active_page(0, "import duplicate").latest_slots["main"].text == "first"


def test_doctype_and_entity_declarations_are_rejected_before_parsing(user):
    """DOCTYPE, external entities and entity expansion never reach the parser."""
    importer = make_user(username="entity-importer", superuser=True)
    before = Page.objects.count()
    external = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE mediawiki [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        f'<mediawiki xmlns="{EXPORT_NAMESPACE}" version="0.10">'
        f"{_page_xml('Import XXE', [_revision_xml('&xxe;')])}</mediawiki>"
    )
    expansion = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>'
        f'<mediawiki xmlns="{EXPORT_NAMESPACE}" version="0.10">'
        f"{_page_xml('Import Laughs', [_revision_xml('&lol2;')])}</mediawiki>"
    )

    for document in (external, expansion):
        with pytest.raises(ImportValidationError):
            import_xml(data=document, performer=importer)
    assert Page.objects.count() == before


def test_malformed_xml_and_unsupported_roots_are_rejected(user):
    """Malformed XML and a non-mediawiki root raise one typed error."""
    importer = make_user(username="malformed-importer", superuser=True)

    with pytest.raises(ImportValidationError):
        import_xml(data="<mediawiki", performer=importer)
    with pytest.raises(ImportValidationError):
        import_xml(data='<html version="0.10"></html>', performer=importer)
    with pytest.raises(ImportValidationError):
        import_xml(
            data=_document(_page_xml("Import Version", [_revision_xml("x")]), version="9.9"),
            performer=importer,
        )


def test_size_depth_and_text_ceilings_are_enforced(user, monkeypatch):
    """Document bytes, tree depth and per-revision text are all bounded."""
    importer = make_user(username="bounds-importer", superuser=True)
    document = _document(_page_xml("Import Bounds", [_revision_xml("0123456789")]))

    monkeypatch.setattr(xml_import, "MAX_IMPORT_BYTES", 50)
    with pytest.raises(ImportValidationError):
        import_xml(data=document, performer=importer)

    monkeypatch.setattr(xml_import, "MAX_IMPORT_BYTES", 10 * 1024 * 1024)
    monkeypatch.setattr(xml_import, "MAX_IMPORT_DEPTH", 2)
    with pytest.raises(ImportValidationError):
        import_xml(data=document, performer=importer)

    monkeypatch.setattr(xml_import, "MAX_IMPORT_DEPTH", 64)
    monkeypatch.setattr(xml_import, "MAX_IMPORT_TEXT_BYTES", 5)
    result = import_xml(data=document, performer=importer, dry_run=True)
    assert result.error_count == 1
    assert "text size" in result.pages[0].message
    assert Page.objects.count() == 0


def test_model_validation_accepts_only_textual_models(user):
    """A JSON revision is reported while a Markdown page in the same file imports."""
    document = _document(
        _page_xml("Import Json", [_revision_xml("{}", model="json")]),
        _page_xml("Import Markdown", [_revision_xml("# Heading", model="markdown")]),
    )
    importer = make_user(username="model-importer", superuser=True)

    result = import_xml(data=document, performer=importer)

    assert result.error_count == 1
    assert result.pages[0].status == STATUS_ERROR
    assert "Unsupported content model" in result.pages[0].message
    assert result.created_count == 1
    imported = _active_page(0, "import markdown")
    assert imported.latest_slots["main"].content_model == "markdown"


def test_permission_denial_is_global_and_edit_rights_are_per_page(user):
    """Import needs ``core.import_data``; page writes still need edit rights."""
    document = _document(_page_xml("Import Denied", [_revision_xml("body")]))
    plain = make_user(username="import-plain")
    with pytest.raises(PermissionDenied):
        import_xml(data=document, performer=plain)

    import_only = make_user(username="import-only")
    import_only.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="import_data")
    )
    import_only = User.objects.get(pk=import_only.pk)
    result = import_xml(data=document, performer=import_only, dry_run=True)
    assert result.error_count == 1
    assert "may not create" in result.pages[0].message
    assert Page.objects.count() == 0


def test_dry_run_reports_without_writing(user):
    """A dry run parses and evaluates but creates no page or revision."""
    document = _document(_page_xml("Import Dry Run", [_revision_xml("body")]))
    importer = make_user(username="dry-importer", superuser=True)
    pages_before = Page.objects.count()
    revisions_before = Revision.objects.count()

    result = import_xml(data=document, performer=importer, dry_run=True)

    assert result.dry_run is True
    assert result.created_count == 1
    assert result.pages[0].status == STATUS_WOULD_CREATE
    assert Page.objects.count() == pages_before
    assert Revision.objects.count() == revisions_before


def test_unknown_contributor_is_preserved_as_an_anonymous_name(user):
    """A username that does not map to a local account stays on the revision header."""
    document = _document(
        _page_xml(
            "Import Anonymous",
            [_revision_xml("body", username="Mystery Editor")],
        )
    )
    importer = make_user(username="anonymous-importer", superuser=True)

    result = import_xml(data=document, performer=importer)

    assert result.created_count == 1
    created_id = result.pages[0].page_id
    assert created_id is not None
    imported = Page.objects.get(pk=created_id)
    revision = imported.current_revision
    assert revision is not None
    assert revision.author_id is None
    assert revision.author_name == "Mystery Editor"


def test_page_level_errors_do_not_stop_other_pages(user):
    """An invalid title is reported while valid pages in the same file still import."""
    document = _document(
        _page_xml("", [_revision_xml("no title")]),
        _page_xml("Import Survivor", [_revision_xml("fine")]),
    )
    importer = make_user(username="partial-importer", superuser=True)

    result = import_xml(data=document, performer=importer)

    assert result.error_count == 1
    assert result.created_count == 1
    assert result.pages[0].status == STATUS_ERROR
    assert result.pages[1].status == STATUS_CREATED
