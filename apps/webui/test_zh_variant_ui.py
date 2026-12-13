"""End-to-end tests for Chinese variant selection and render-time conversion."""

from __future__ import annotations

import re
from urllib.parse import quote

import pytest
from django.test import Client
from django.utils import translation

from apps.core.constants import SlotRole
from apps.core.services.revisions import get_revision_state
from apps.user.services.preferences import get_preferences
from tests.factories import make_page, make_revision

pytestmark = pytest.mark.django_db


def test_zh_hant_catalogue_contains_traditional_translations():
    """The generated zh_Hant catalogue is selectable and actually Traditional."""
    with translation.override("zh-hant"):
        assert translation.gettext("Edit") == "編輯"
        assert translation.gettext("Preferences") == "偏好設置"
        assert translation.gettext("Page content") == "頁面內容"


def test_footer_switch_activates_the_traditional_catalogue():
    """Posting the footer form keeps ``next`` and renders Traditional Chinese."""
    client = Client()

    response = client.post(
        "/i18n/setlang/",
        {"language": "zh-hant", "next": "/recent-changes/"},
    )

    assert response.status_code == 302
    assert response["Location"] == "/recent-changes/"
    body = client.get("/recent-changes/").content.decode()
    assert '<html lang="zh-hant" dir="ltr">' in body
    assert "頁面操作" in body
    assert '<option value="zh-hant" selected>' in body


def test_regional_switch_keeps_the_regional_code():
    """``zh-tw`` keeps its code for content while activating zh_Hant."""
    client = Client()

    client.post("/i18n/setlang/", {"language": "zh-tw", "next": "/recent-changes/"})
    body = client.get("/recent-changes/").content.decode()

    assert '<html lang="zh-tw" dir="ltr">' in body
    assert "頁面操作" in body
    assert "台灣正體" in body
    assert '<option value="zh-tw" selected>' in body


def test_preferences_persist_the_regional_variant(user):
    """Saving a regional code stores it and activates the script catalogue."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/preferences/",
        {
            "section": "profile",
            "real_name": "",
            "signature": "",
            "language": "zh-hk",
            "timezone": "",
        },
    )

    assert response.status_code == 302
    assert client.session["_language"] == "zh-hk"
    assert get_preferences(user).language == "zh-hk"
    body = client.get("/preferences/").content.decode()
    assert '<html lang="zh-hk" dir="ltr">' in body
    assert "偏好設置" in body
    assert '<option value="zh-hk" selected>' in body


def test_web_ui_converts_text_but_not_link_targets_or_stored_content(user):
    """Reading converts prose and captions while link targets stay untouched."""
    source = "软件 [[软件|软件]] [[Category:软件]]"
    page = make_page(
        title="Variant Page",
        main=source,
        author=user,
        content_model="wikitext",
    )
    client = Client()

    body = client.get("/wiki/Variant_Page", HTTP_ACCEPT_LANGUAGE="zh-tw").content.decode()

    assert "軟體" in body
    expected_href = "/wiki/" + quote("软件")
    assert f'href="{expected_href}"' in body
    assert "Category:软件" not in body  # category links are hidden by the renderer
    revision = page.current_revision
    assert revision is not None
    assert get_revision_state(revision)[SlotRole.MAIN].text == source


def test_web_ui_applies_hidden_conversion_rules(user):
    """``-{H|...}-`` rules apply page-wide and never reach the output."""
    make_page(
        title="Rule Page",
        main="-{H|zh-hans:软件;zh-hant:軟體;}-软件",
        author=user,
        content_model="wikitext",
    )

    body = Client().get("/wiki/Rule_Page", HTTP_ACCEPT_LANGUAGE="zh-tw").content.decode()

    assert "軟體" in body
    assert "-{H" not in body
    assert "zh-hans:软件" not in body


def test_english_reader_sees_the_original_text(user):
    """A non-Chinese request leaves page text exactly as stored."""
    make_page(
        title="Plain Page",
        main="软件 [[软件|软件]]",
        author=user,
        content_model="wikitext",
    )

    body = Client().get("/wiki/Plain_Page").content.decode()

    assert "软件" in body
    assert "軟體" not in body


def test_edit_preview_converts_the_displayed_html(user):
    """The editor preview is a display surface and uses the same conversion."""
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Preview_Variant/preview",
        {"main": "软件"},
        HTTP_ACCEPT_LANGUAGE="zh-tw",
    )

    assert response.status_code == 200
    assert "軟體" in response.json()["html"]


def test_edit_textarea_is_never_converted(user):
    """The editor shows stored source, not the reader's converted variant."""
    make_page(
        title="Edit Variant",
        main="软件正文",
        author=user,
        content_model="wikitext",
    )
    client = Client()
    client.force_login(user)

    body = client.get("/edit/Edit_Variant", HTTP_ACCEPT_LANGUAGE="zh-tw").content.decode()
    match = re.search(r"<textarea[^>]*>(.*?)</textarea>", body, re.DOTALL)

    assert match is not None
    assert "软件正文" in match.group(1)
    assert "軟體" not in match.group(1)


def test_diff_view_converts_displayed_source(user):
    """The browser diff shows converted source text without changing revisions."""
    page = make_page(
        title="Diff Variant",
        main="软件",
        author=user,
        content_model="wikitext",
    )
    make_revision(page, author=user, main="软件更新")
    page.refresh_from_db()
    revision = page.current_revision
    assert revision is not None

    body = (
        Client()
        .get(
            f"/wiki/Diff_Variant?diff=prev&oldid={revision.pk}",
            HTTP_ACCEPT_LANGUAGE="zh-tw",
        )
        .content.decode()
    )

    assert "軟體" in body
    assert get_revision_state(revision)[SlotRole.MAIN].text == "软件更新"


def test_action_parse_matches_the_web_ui_render(api_client, user):
    """MediaWiki ``action=parse`` uses the same variant conversion as the browser."""
    make_page(
        title="Parse Variant",
        main="软件 [[软件|软件]]",
        author=user,
        content_model="wikitext",
    )
    web = Client().get("/wiki/Parse_Variant", HTTP_ACCEPT_LANGUAGE="zh-tw").content.decode()

    response = api_client.get(
        "/api.php",
        {"action": "parse", "page": "Parse_Variant"},
        HTTP_ACCEPT_LANGUAGE="zh-tw",
    )

    assert response.status_code == 200
    html = response.data["parse"]["text"]["*"]
    assert "軟體" in html
    assert f'href="/wiki/{quote("软件")}"' in html
    assert html in web


def test_api_source_fields_are_not_converted(api_client, user):
    """``action=query`` returns stored source, never the converted rendering."""
    make_page(
        title="Source Variant",
        main="软件正文",
        author=user,
        content_model="wikitext",
    )

    response = api_client.get(
        "/api.php",
        {
            "action": "query",
            "prop": "revisions",
            "rvprop": "content",
            "title": "Source_Variant",
        },
        HTTP_ACCEPT_LANGUAGE="zh-tw",
    )

    assert response.status_code == 200
    raw = response.content.decode()
    assert "软件正文" in raw
    assert "軟體" not in raw
