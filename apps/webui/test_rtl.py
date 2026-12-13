"""End-to-end tests for right-to-left layout direction."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client, override_settings

from apps.user.services.preferences import get_preferences
from apps.webui.templatetags.webui_tags import icon
from common.text_direction import (
    direction_for_language,
    is_rtl_language,
    normalize_direction,
)
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _html_attributes(body: str) -> tuple[str, str]:
    """Return the rendered ``lang`` and ``dir`` attributes of the root element."""
    match = re.search(r'<html lang="([^"]*)" dir="([^"]*)">', body)
    assert match is not None, "the root element must carry lang and dir"
    return match.group(1), match.group(2)


def _preference_post(**overrides: str) -> dict[str, str]:
    """Return a complete profile-section POST payload for the preferences page."""
    payload = {
        "section": "profile",
        "real_name": "",
        "signature": "",
        "language": "",
        "text_direction": "",
        "timezone": "",
    }
    payload.update(overrides)
    return payload


def test_direction_helpers_use_primary_language_subtags():
    """Regional and underscore forms resolve by their primary subtag."""
    assert is_rtl_language("ar-EG")
    assert is_rtl_language("he_IL")
    assert not is_rtl_language("en")
    assert direction_for_language("fa") == "rtl"
    assert direction_for_language("zh-hant") == "ltr"
    assert normalize_direction("RTL") == "rtl"
    assert normalize_direction("sideways") == ""


def test_default_direction_is_left_to_right():
    """An English reader gets an LTR document with no override."""
    body = Client().get("/search/").content.decode()

    language, direction = _html_attributes(body)

    assert language == "en"
    assert direction == "ltr"


def test_preview_parameter_mirrors_the_shell():
    """``?text_direction=rtl`` previews the mirrored layout for one response."""
    body = Client().get("/search/", {"text_direction": "rtl"}).content.decode()

    assert _html_attributes(body) == ("en", "rtl")


def test_preview_parameter_ignores_unknown_values():
    """An invalid preview value falls back to the language direction."""
    body = Client().get("/search/", {"text_direction": "sideways"}).content.decode()

    assert _html_attributes(body) == ("en", "ltr")


def test_chinese_language_remains_left_to_right():
    """The shipped Chinese catalogues read left-to-right."""
    client = Client()
    client.post("/i18n/setlang/", {"language": "zh-hans", "next": "/search/"})

    body = client.get("/search/").content.decode()

    assert _html_attributes(body) == ("zh-hans", "ltr")


@override_settings(LANGUAGES=[("en", "English"), ("ar", "العربية")])
def test_advertised_rtl_language_selects_right_to_left():
    """A site that adds an RTL catalogue gets RTL direction from the cookie.

    The interface text falls back to English because no Arabic catalogue is
    shipped; direction and translation remain separate decisions.
    """
    client = Client()
    response = client.post("/i18n/setlang/", {"language": "ar", "next": "/search/"})
    assert response.status_code == 302

    body = client.get("/search/").content.decode()

    assert _html_attributes(body) == ("ar", "rtl")


def test_anonymous_session_direction_override():
    """A session override previews RTL for an anonymous reader."""
    client = Client()
    session = client.session
    session["_text_direction"] = "rtl"
    session.save()

    body = client.get("/search/").content.decode()

    assert _html_attributes(body) == ("en", "rtl")


def test_preference_round_trip_and_control():
    """Saving the preference stores it, copies it to the session and renders it."""
    user = make_user(username="rtl-reader")
    client = Client()
    client.force_login(user)

    response = client.post("/preferences/", _preference_post(text_direction="rtl"))

    assert response.status_code == 302
    assert get_preferences(user).text_direction == "rtl"
    assert client.session["_text_direction"] == "rtl"

    body = client.get("/preferences/").content.decode()
    assert 'name="text_direction"' in body
    assert 'value="rtl" selected' in body
    assert _html_attributes(body) == ("en", "rtl")


def test_clearing_the_preference_restores_the_language_direction():
    """Choosing Automatic removes the session override and returns to LTR."""
    user = make_user(username="auto-reader")
    client = Client()
    client.force_login(user)
    client.post("/preferences/", _preference_post(text_direction="rtl"))

    response = client.post("/preferences/", _preference_post(text_direction=""))

    assert response.status_code == 302
    assert get_preferences(user).text_direction == ""
    assert "_text_direction" not in client.session
    assert _html_attributes(client.get("/search/").content.decode()) == ("en", "ltr")


def test_rtl_stylesheet_rules_exist():
    """The stylesheet carries the mirrored rules the shell depends on."""
    css = Path(settings.BASE_DIR, "apps/webui/static/webui/djanki.css").read_text(encoding="utf-8")

    assert '[dir="rtl"] .search__input' in css
    assert '[dir="rtl"] .prose blockquote' in css
    assert '[dir="rtl"] .icon--directional' in css
    assert '[dir="rtl"] .prose pre' in css
    assert "@media print" in css


def test_ltr_stylesheet_defaults_are_unchanged():
    """RTL rules are additive; the left-to-right declarations stay byte-identical."""
    css = Path(settings.BASE_DIR, "apps/webui/static/webui/djanki.css").read_text(encoding="utf-8")

    assert "padding: 0 6.5rem 0 2.6rem;" in css
    assert "grid-template-columns: var(--sidebar) minmax(0, 1fr);" in css
    assert "grid-template-columns: minmax(0, var(--reading)) minmax(0, var(--outline));" in css


def test_only_directional_icons_are_marked_for_mirroring():
    """Arrows and exit symbols mirror; neutral symbols keep their orientation."""
    assert "icon--directional" in icon("arrow-right")
    assert "icon--directional" in icon("log-out")
    assert "icon--directional" not in icon("search")
    assert "icon--directional" not in icon("chevron-down")
