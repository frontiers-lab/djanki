"""Action API completion tests: selectors, composition, generators, XML (ADR 0059)."""

from __future__ import annotations

from typing import Any

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

import pytest

from apps.core.services.pages import create_page, edit_page
from apps.file.services.files import upload_file

pytestmark = pytest.mark.django_db


def _pages(response):
    """Return the ``query.pages`` mapping from a response."""
    return response.data["query"]["pages"]


def _xml(response) -> str:
    """Return the decoded XML body of a response."""
    return response.content.decode()


def _multi_page(user) -> tuple[Any, Any]:
    """Create two ordinary pages for selector tests."""
    first = create_page(title="Selector One", main_content="One", author=user).value
    second = create_page(title="Selector Two", main_content="Two", author=user).value
    return first, second


# ---------------------------------------------------------------------------
# Selectors
# ---------------------------------------------------------------------------


def test_titles_selector_returns_multiple_pages(api_client, user):
    """``titles`` returns every resolved page keyed by page id."""
    first, second = _multi_page(user)

    response = api_client.get(
        "/api.php",
        {"action": "query", "titles": "Selector One|Selector Two"},
    )

    assert response.status_code == 200
    pages = _pages(response)
    assert set(pages) == {str(first.pk), str(second.pk)}
    assert pages[str(first.pk)]["title"] == "Selector One"
    assert pages[str(second.pk)]["title"] == "Selector Two"


def test_titles_selector_marks_missing_entries(api_client, user):
    """A missing title in a plural selector is a MediaWiki ``missing`` page."""
    first, _second = _multi_page(user)

    response = api_client.get(
        "/api.php",
        {"action": "query", "titles": "Selector One|Selector Missing"},
    )

    pages = _pages(response)
    assert str(first.pk) in pages
    missing = [page for page in pages.values() if page.get("missing") == ""]
    assert len(missing) == 1
    assert missing[0]["title"] == "Selector Missing"


def test_pageids_selector_and_unknown_ids(api_client, user):
    """``pageids`` selects pages and reports unknown ids as missing."""
    first, second = _multi_page(user)

    response = api_client.get(
        "/api.php",
        {"action": "query", "pageids": f"{first.pk}|{second.pk}|999999"},
    )

    pages = _pages(response)
    assert pages[str(first.pk)]["title"] == "Selector One"
    assert pages[str(second.pk)]["title"] == "Selector Two"
    assert pages["999999"]["missing"] == ""


def test_revids_selector_resolves_each_revision_page(api_client, user):
    """``revids`` returns the page that owns each revision, de-duplicated."""
    page = create_page(title="Rev Selector", main_content="One", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    page.refresh_from_db()
    second = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first_revid,
        main="Two",
    ).value

    response = api_client.get(
        "/api.php",
        {"action": "query", "revids": f"{first_revid}|{second.pk}"},
    )

    pages = _pages(response)
    assert set(pages) == {str(page.pk)}

    unknown = api_client.get("/api.php", {"action": "query", "revids": "999999"})
    assert unknown.status_code == 200
    assert unknown.data["error"]["code"] == "nosuchrevid"


def test_selector_ids_are_validated(api_client):
    """Non-numeric selector ids are ``badvalue`` errors with a field detail."""
    response = api_client.get("/api.php", {"action": "query", "pageids": "1|not-a-number"})

    assert response.status_code == 200
    assert response.data["error"]["code"] == "badvalue"
    assert "pageids" in response.data["error"]["details"]


# ---------------------------------------------------------------------------
# meta=tokens
# ---------------------------------------------------------------------------


def test_meta_tokens_returns_session_tokens(api_client):
    """``meta=tokens`` returns CSRF-style values tied to the session."""
    response = api_client.get("/api.php", {"action": "query", "meta": "tokens"})
    anonymous = APIClient().get("/api.php", {"action": "query", "meta": "tokens"})

    assert response.status_code == 200
    tokens = response.data["query"]["tokens"]
    assert tokens["csrf"]
    assert tokens["csrf"] == tokens["edit"] == tokens["watch"]
    assert anonymous.data["query"]["tokens"]["csrf"]


def test_missing_token_is_not_rejected(api_client):
    """Djanki documents missing-token writes as accepted compatibility."""
    response = api_client.post(
        "/api.php",
        {"action": "edit", "title": "Tokenless Page", "text": "Body"},
        format="json",
    )

    assert response.status_code == 200
    assert response.data["edit"]["result"] == "Success"


# ---------------------------------------------------------------------------
# Multi-module composition
# ---------------------------------------------------------------------------


def test_prop_list_and_meta_compose_in_one_query(api_client, user):
    """``prop``, ``list`` and ``meta`` contribute sections to one response."""
    page = create_page(title="Composed Page", main_content="Body", author=user).value

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Composed Page",
            "prop": "info",
            "list": "allpages",
            "meta": "userinfo",
        },
    )

    assert response.status_code == 200
    query = response.data["query"]
    assert str(page.pk) in query["pages"]
    assert "allpages" in query
    assert query["userinfo"]["name"] == "alice"


def test_composed_continuation_keys_merge(api_client, user):
    """Composition merges each module's continuation key under one marker."""
    create_page(title="Continuation A", main_content="A", author=user)
    create_page(title="Continuation B", main_content="B", author=user)

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "allpages",
            "aplimit": 1,
            "meta": "tokens",
        },
    )

    assert response.status_code == 200
    assert response.data["continue"]["continue"] == "||"
    assert response.data["continue"]["apcontinue"]
    assert "tokens" in response.data["query"]


# ---------------------------------------------------------------------------
# Generators
# ---------------------------------------------------------------------------


def test_generator_allpages_feeds_props(api_client, user):
    """``generator=allpages`` selects pages and applies the requested prop."""
    first = create_page(title="Generator Alpha", main_content="A", author=user).value
    second = create_page(title="Generator Beta", main_content="B", author=user).value

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "generator": "allpages",
            "gaplimit": 10,
            "prop": "info",
            "inprop": "url",
        },
    )

    assert response.status_code == 200
    pages = _pages(response)
    assert {str(first.pk), str(second.pk)} <= set(pages)
    assert pages[str(first.pk)]["fullurl"]


def test_generator_allpages_is_bounded_and_continues(api_client, user):
    """A generator limit bounds pages and emits ``gapcontinue``."""
    for index in range(4):
        create_page(title=f"Generated {index}", main_content="x", author=user)

    first = api_client.get(
        "/api.php",
        {"action": "query", "generator": "allpages", "gaplimit": 2, "prop": "info"},
    )

    assert len(_pages(first)) == 2
    assert first.data["continue"]["gapcontinue"]

    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "generator": "allpages",
            "gaplimit": 2,
            "prop": "info",
            "gapcontinue": first.data["continue"]["gapcontinue"],
        },
    )
    assert second.status_code == 200
    assert len(_pages(second)) == 2


def test_generator_categorymembers_uses_active_bindings(api_client, user):
    """``generator=categorymembers`` walks active category bindings."""
    from tests.factories import make_page

    member = make_page(title="Category Member", categories=["Gen Category"], author=user)
    make_page(title="Unrelated Page", main_content="x", author=user)

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "generator": "categorymembers",
            "gcmtitle": "Category:Gen Category",
            "gcmlimit": 10,
            "prop": "categories",
        },
    )

    assert response.status_code == 200
    pages = _pages(response)
    assert str(member.pk) in pages
    titles = {page["title"] for page in pages.values()}
    assert "Unrelated Page" not in titles


def test_list_categorymembers_returns_rows_and_continuation(api_client, user):
    """``list=categorymembers`` exposes sortkey rows with an offset token."""
    from tests.factories import make_page

    first = make_page(title="Member A", categories=["List Category"], author=user)
    second = make_page(title="Member B", categories=["List Category"], author=user)

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": "Category:List Category",
            "cmlimit": 1,
        },
    )

    assert response.status_code == 200
    rows = response.data["query"]["categorymembers"]
    assert len(rows) == 1
    assert rows[0]["pageid"] in {first.pk, second.pk}
    assert response.data["continue"]["cmcontinue"] == 1


def test_unknown_generator_and_missing_category_are_errors(api_client):
    """Unknown generators and categorymembers without a title are ``badvalue``."""
    unknown = api_client.get("/api.php", {"action": "query", "generator": "random"})
    missing_category = api_client.get("/api.php", {"action": "query", "list": "categorymembers"})

    assert unknown.data["error"]["code"] == "badvalue"
    assert "generator" in unknown.data["error"]["details"]
    assert missing_category.data["error"]["code"] == "badvalue"
    assert "cmtitle" in missing_category.data["error"]["details"]


# ---------------------------------------------------------------------------
# Continuation
# ---------------------------------------------------------------------------


def _page_with_three_revisions(user):
    """Create a page with three revisions and return the page and revids."""
    page = create_page(title="Paged History", main_content="One", author=user).value
    first = page.current_revision_id
    assert first is not None
    page.refresh_from_db()
    second = edit_page(page_id=page.pk, author=user, base_revid=first, main="Two").value.pk
    page.refresh_from_db()
    third = edit_page(page_id=page.pk, author=user, base_revid=second, main="Three").value.pk
    return page, [first, second, third]


def test_prop_revisions_continuation(api_client, user):
    """``rvcontinue`` pages through history newest first."""
    page, revids = _page_with_three_revisions(user)

    first = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged History",
            "prop": "revisions",
            "rvprop": "ids",
            "rvlimit": 2,
        },
    )
    first_rows = _pages(first)[str(page.pk)]["revisions"]
    assert [row["revid"] for row in first_rows] == [revids[2], revids[1]]
    token = first.data["continue"]["rvcontinue"]

    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged History",
            "prop": "revisions",
            "rvprop": "ids",
            "rvlimit": 2,
            "rvcontinue": token,
        },
    )
    second_rows = _pages(second)[str(page.pk)]["revisions"]
    assert [row["revid"] for row in second_rows] == [revids[0]]
    assert "continue" not in second.data


def test_prop_revisions_newest_and_direction(api_client, user):
    """``rvdir=newer`` walks oldest first and ``rvstart``/``rvend`` bound it."""
    page, revids = _page_with_three_revisions(user)

    newer = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged History",
            "prop": "revisions",
            "rvprop": "ids",
            "rvdir": "newer",
            "rvlimit": 3,
        },
    )
    rows = _pages(newer)[str(page.pk)]["revisions"]
    assert [row["revid"] for row in rows] == revids

    from apps.core.models.revision import Revision

    latest = Revision.objects.get(pk=revids[2])
    bounded = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged History",
            "prop": "revisions",
            "rvprop": "ids",
            "rvend": latest.created_at.isoformat(),
        },
    )
    bounded_rows = _pages(bounded)[str(page.pk)]["revisions"]
    assert [row["revid"] for row in bounded_rows] == [revids[2]]

    invalid = api_client.get(
        "/api.php",
        {"action": "query", "title": "Paged History", "rvstart": "not-a-date"},
    )
    assert invalid.data["error"]["code"] == "badvalue"
    assert "rvstart" in invalid.data["error"]["details"]


def test_prop_categories_links_and_images_continuation(api_client, user):
    """``clcontinue``/``plcontinue``/``imcontinue`` page generated props."""
    from tests.factories import make_page

    page = make_page(
        title="Paged Props",
        main="[[One]] [[Two]] [[File:A.png]] [[File:B.png]]",
        categories=["Cat One", "Cat Two"],
        author=user,
    )

    categories = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged Props",
            "prop": "categories",
            "cllimit": 1,
        },
    )
    category_rows = _pages(categories)[str(page.pk)]["categories"]
    assert len(category_rows) == 1
    assert categories.data["continue"]["clcontinue"] == 1

    next_categories = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "Paged Props",
            "prop": "categories",
            "cllimit": 1,
            "clcontinue": 1,
        },
    )
    assert len(_pages(next_categories)[str(page.pk)]["categories"]) == 1

    links = api_client.get(
        "/api.php",
        {"action": "query", "title": "Paged Props", "prop": "links", "pllimit": 1},
    )
    assert len(_pages(links)[str(page.pk)]["links"]) == 1
    assert links.data["continue"]["plcontinue"] == 1

    images = api_client.get(
        "/api.php",
        {"action": "query", "title": "Paged Props", "prop": "images", "imlimit": 1},
    )
    assert len(_pages(images)[str(page.pk)]["images"]) == 1
    assert images.data["continue"]["imcontinue"] == 1


def test_imageinfo_continuation_lists_file_versions(api_client, user, settings, tmp_path):
    """``iilimit``/``iicontinue`` page through immutable file versions."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = upload_file(
        uploaded_file=SimpleUploadedFile("versioned.txt", b"one"),
        author=user,
        title="Versioned.txt",
    ).value
    upload_file(
        uploaded_file=SimpleUploadedFile("versioned.txt", b"two"),
        author=user,
        title="Versioned.txt",
        base_revision=record.current_revision_id,
    )

    first = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "File:Versioned.txt",
            "prop": "imageinfo",
            "iilimit": 1,
        },
    )
    payload = _pages(first)[str(record.pk)]
    assert len(payload["imageinfo"]) == 1
    assert first.data["continue"]["iicontinue"] == 1

    second = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "File:Versioned.txt",
            "prop": "imageinfo",
            "iilimit": 1,
            "iicontinue": 1,
        },
    )
    older = _pages(second)[str(record.pk)]["imageinfo"]
    assert len(older) == 1
    assert older[0]["size"] == len(b"one")


# ---------------------------------------------------------------------------
# New actions
# ---------------------------------------------------------------------------


def test_compare_action_returns_diff_body(api_client, user):
    """``action=compare`` compares two explicit revisions."""
    page = create_page(title="Compare Page", main_content="Old", author=user).value
    first = page.current_revision_id
    assert first is not None
    page.refresh_from_db()
    second = edit_page(page_id=page.pk, author=user, base_revid=first, main="New").value.pk

    response = api_client.get(
        "/api.php",
        {"action": "compare", "fromrev": first, "torev": second},
    )
    by_title = api_client.get(
        "/api.php",
        {"action": "compare", "fromtitle": "Compare Page", "totitle": "Compare Page"},
    )

    assert response.status_code == 200
    compare = response.data["compare"]
    assert compare["fromrevid"] == first
    assert compare["torevid"] == second
    assert "<pre>" in compare["body"]
    assert by_title.status_code == 200
    assert by_title.data["compare"]["torevid"] == second

    missing = api_client.get("/api.php", {"action": "compare", "fromrev": first})
    assert missing.data["error"]["code"] == "badvalue"


def test_expandtemplates_action_expands_a_template(api_client, user):
    """``action=expandtemplates`` runs the shared template expander."""
    create_page(
        title="Greeting Template",
        namespace=10,
        main_content="Hello {{{1}}}",
        author=user,
    )

    response = api_client.get(
        "/api.php",
        {
            "action": "expandtemplates",
            "text": "{{Greeting Template|world}}",
            "title": "Expand Page",
        },
    )

    assert response.status_code == 200
    assert response.data["expandtemplates"]["wikitext"] == "Hello world"

    missing = api_client.get("/api.php", {"action": "expandtemplates"})
    assert missing.data["error"]["code"] == "badvalue"
    assert "text" in missing.data["error"]["details"]


def test_purge_action_reports_existing_and_missing_titles(api_client, user):
    """``action=purge`` is a validated no-op that returns MediaWiki rows."""
    page = create_page(title="Purge Page", main_content="x", author=user).value

    response = api_client.post(
        "/api.php",
        {
            "action": "purge",
            "titles": "Purge Page|Purge Missing",
            "pageids": str(page.pk),
        },
        format="json",
    )

    assert response.status_code == 200
    rows = response.data["purge"]
    assert sum(1 for row in rows if row.get("purged") == "") == 2
    assert any(row.get("missing") == "" for row in rows)

    over_get = api_client.get("/api.php", {"action": "purge", "title": "Purge Page"})
    assert over_get.data["error"]["code"] == "badvalue"


def test_paraminfo_and_help_are_static(api_client):
    """``action=paraminfo`` and ``action=help`` return static metadata."""
    response = api_client.get("/api.php", {"action": "paraminfo", "modules": "query|edit"})
    help_response = api_client.get("/api.php", {"action": "help"})

    assert response.status_code == 200
    modules = response.data["paraminfo"]["modules"]
    assert [module["name"] for module in modules] == ["query", "edit"]
    assert modules[0]["class"] == "ApiQuery"
    assert help_response.status_code == 200
    assert help_response.data["help"]["help"]["root"]

    unknown = api_client.get("/api.php", {"action": "paraminfo", "modules": "nope"})
    assert unknown.data["error"]["code"] == "badvalue"
    assert "modules" in unknown.data["error"]["details"]


def test_emailuser_action_sends_one_message(api_client, user, plain_user):
    """``action=emailuser`` calls the user email service."""
    user.email = "sender@example.com"
    user.email_confirmed_at = timezone.now()
    user.save(update_fields=["email", "email_confirmed_at"])
    plain_user.email = "target@example.com"
    plain_user.save(update_fields=["email"])

    response = api_client.post(
        "/api.php",
        {
            "action": "emailuser",
            "target": "bob",
            "subject": "Hello",
            "text": "A wiki message",
        },
        format="json",
    )

    assert response.status_code == 200
    assert response.data["emailuser"]["result"] == "Success"
    assert len(mail.outbox) == 1

    missing = api_client.post(
        "/api.php",
        {"action": "emailuser", "target": "nobody", "subject": "Hi", "text": "Hi"},
        format="json",
    )
    assert missing.data["error"]["code"] == "badvalue"
    assert "target" in missing.data["error"]["details"]


# ---------------------------------------------------------------------------
# XML format
# ---------------------------------------------------------------------------


def test_format_xml_renders_success(api_client, user):
    """``format=xml`` renders the same page payload as XML."""
    page = create_page(title="XML Page", main_content="Body", author=user).value

    response = api_client.get(
        "/api.php",
        {"action": "query", "title": "XML Page", "format": "xml"},
    )

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/xml")
    body = _xml(response)
    assert body.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert "<api>" in body
    assert "<query>" in body
    assert f'<page pageid="{page.pk}"' in body
    assert 'title="XML Page"' in body


def test_format_xml_renders_errors(api_client):
    """Error responses keep the MediaWiki envelope in XML."""
    response = api_client.get(
        "/api.php",
        {"action": "parse", "format": "xml"},
    )

    assert response.status_code == 200
    body = _xml(response)
    assert body.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<error code="badvalue"' in body
    assert "info=" in body


def test_format_xml_carries_revision_content(api_client, user):
    """Revision text appears as element content in XML."""
    create_page(title="XML Revisions", main_content="Body", author=user)

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "title": "XML Revisions",
            "prop": "revisions",
            "rvprop": "ids|content",
            "format": "xml",
        },
    )

    body = _xml(response)
    assert "<revisions>" in body
    assert "Body" in body


def test_unknown_format_is_rejected(api_client):
    """Only ``json`` and ``xml`` are accepted formats."""
    response = api_client.get("/api.php", {"action": "query", "meta": "siteinfo", "format": "yaml"})

    assert response.data["error"]["code"] == "badvalue"
    assert "format" in response.data["error"]["details"]
