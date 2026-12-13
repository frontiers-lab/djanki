"""Tests for JSON-defined gadgets, user selection and page-shell injection."""

from __future__ import annotations

import json

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.core.services.pages import edit_page, suppress_revision
from apps.interface.services.gadgets import (
    available_gadgets,
    clear_gadget_cache,
    gadget_choices,
    gadget_definitions,
    gadget_payloads,
    parse_gadget_definition,
    selected_gadget_names,
    validate_gadget_definition,
    validate_gadget_selection,
)
from apps.interface.services.messages import clear_interface_cache
from apps.user.models import UserPreferences
from apps.user.services.preferences import get_preferences, update_preferences
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_caches():
    """Isolate the process-wide interface and gadget caches between tests."""
    clear_interface_cache()
    clear_gadget_cache()
    yield
    clear_interface_cache()
    clear_gadget_cache()


def _member(group_name: str, username: str):
    """Create a user and add them to a seeded group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name=group_name))
    return user


def _definition_text(**overrides) -> str:
    """Return a valid gadget definition JSON string with overrides applied."""
    data = {
        "title": "Test gadget",
        "description": "Adds a marker to the page.",
        "scripts": ["Djanki:Gadget-test.js"],
        "styles": [],
        "default": True,
        "targets": ["desktop"],
    }
    data.update(overrides)
    return json.dumps(data)


def _script_page(author, title: str = "Djanki:Gadget-test.js", text: str = "window.gadget=1;"):
    """Create a gadget script asset page in namespace 8."""
    return make_page(title=title, main=text, author=author)


def _gadget_page(author, name: str = "Gadget-test", **overrides):
    """Create a gadget definition page with valid JSON."""
    return make_page(
        title=f"Djanki:{name}",
        main=_definition_text(**overrides),
        author=author,
    )


def _home(author):
    """Create an ordinary page so the base template can be requested."""
    return make_page(title="Home", main="Welcome", author=author)


def _page_url() -> str:
    """Return the read URL for the test home page."""
    return reverse("wiki-page", kwargs={"title": "Home"})


# Parsing and validation


def test_parse_gadget_definition_accepts_the_documented_schema():
    """A complete definition parses title, assets, default and targets."""
    definition = parse_gadget_definition("Gadget-test", _definition_text())

    assert definition.valid
    assert definition.name == "Gadget-test"
    assert definition.title == "Test gadget"
    assert definition.description == "Adds a marker to the page."
    assert definition.scripts == ("Djanki:Gadget-test.js",)
    assert definition.default is True
    assert definition.targets == ("desktop",)


def test_parse_rejects_broken_json_and_missing_fields():
    """Malformed JSON, a non-object, and an empty title are reported, not raised."""
    assert "Invalid JSON" in parse_gadget_definition("Gadget-x", "{not json").errors[0]

    non_object = parse_gadget_definition("Gadget-x", "[]")
    assert "JSON object" in non_object.errors[0]

    missing_title = parse_gadget_definition(
        "Gadget-x",
        json.dumps({"scripts": ["Djanki:Gadget-x.js"]}),
    )
    assert any("title" in error for error in missing_title.errors)


def test_parse_rejects_unknown_targets_and_empty_payloads():
    """A gadget needs at least one asset and may only use known targets."""
    definition = parse_gadget_definition(
        "Gadget-x",
        json.dumps({"title": "X", "scripts": [], "styles": [], "targets": ["tv"]}),
    )

    assert any("at least one script or style" in error for error in definition.errors)
    assert any("Unknown target" in error for error in definition.errors)


def test_definition_resolves_existing_assets_into_payloads():
    """Valid references become concatenated script and style text."""
    admin = _member("interface-admin", "gadget-admin")
    _script_page(admin, title="Djanki:Gadget-test.js", text="window.a=1;")
    make_page(
        title="Djanki:Gadget-test.css",
        main=".gadget{color:red}",
        author=admin,
    )
    _gadget_page(
        admin,
        scripts=["Djanki:Gadget-test.js"],
        styles=["Djanki:Gadget-test.css"],
    )

    definition = gadget_definitions()[0]

    assert definition.valid
    assert definition.script_text == "window.a=1;"
    assert definition.style_text == ".gadget{color:red}"


def test_definition_uses_legacy_mediawiki_alias_assets():
    """A page stored under ``MediaWiki:`` supplies the same namespace-8 asset."""
    admin = _member("interface-admin", "gadget-alias-admin")
    _script_page(admin, title="MediaWiki:Gadget-test.js", text="window.legacy=1;")
    _gadget_page(admin, scripts=["MediaWiki:Gadget-test.js"])

    definition = gadget_definitions()[0]

    assert definition.valid
    assert definition.script_text == "window.legacy=1;"


def test_missing_or_hidden_asset_is_reported_and_disables_the_gadget():
    """A missing reference and a suppressed asset both invalidate the definition."""
    admin = make_user(username="gadget-validation-admin", superuser=True, is_staff=True)
    _gadget_page(admin, scripts=["Djanki:Gadget-missing.js"])

    definition = gadget_definitions()[0]

    assert not definition.valid
    assert any("does not exist" in error for error in definition.errors)
    assert available_gadgets() == ()

    hidden_asset = _script_page(admin, title="Djanki:Gadget-hidden.js", text="window.hidden=1;")
    make_page(
        title="Djanki:Gadget-hidden",
        main=_definition_text(scripts=["Djanki:Gadget-hidden.js"]),
        author=admin,
    )
    suppress_revision(
        revision_id=hidden_asset.current_revision_id,
        author=admin,
        suppressed=True,
    )

    definitions = {item.name: item for item in gadget_definitions()}
    assert not definitions["Gadget-hidden"].valid
    assert any("suppressed" in error for error in definitions["Gadget-hidden"].errors)


def test_validate_gadget_definition_skips_invalid_namespace_references():
    """A script reference outside namespace 8 is rejected."""
    definition = parse_gadget_definition(
        "Gadget-test",
        _definition_text(scripts=["Template:Nope"]),
    )
    validated = validate_gadget_definition(definition)

    assert not validated.valid
    assert any("namespace" in error for error in validated.errors)


# Selection and payloads


def test_default_gadget_is_enabled_without_a_preference_row():
    """A default definition applies to an authenticated reader automatically."""
    admin = _member("interface-admin", "gadget-default-admin")
    reader = _member("user", "gadget-default-reader")
    _script_page(admin)
    _gadget_page(admin)

    assert selected_gadget_names(reader) == {"Gadget-test"}
    _css, js = gadget_payloads(reader)
    assert js == "window.gadget=1;"


def test_opt_in_gadget_requires_a_stored_selection():
    """A ``default: false`` gadget stays off until the reader selects it."""
    admin = _member("interface-admin", "gadget-optin-admin")
    reader = _member("user", "gadget-optin-reader")
    _script_page(admin)
    _gadget_page(admin, default=False)

    assert selected_gadget_names(reader) == set()
    assert gadget_payloads(reader)[1] == ""

    update_preferences(reader, gadgets=["Gadget-test"])

    assert selected_gadget_names(reader) == {"Gadget-test"}
    assert gadget_payloads(reader)[1] == "window.gadget=1;"


def test_explicit_empty_selection_disables_a_default_gadget():
    """Saving an empty checklist turns every gadget off, including defaults."""
    admin = _member("interface-admin", "gadget-empty-admin")
    reader = _member("user", "gadget-empty-reader")
    _script_page(admin)
    _gadget_page(admin, default=True)

    update_preferences(reader, gadgets=[])

    assert selected_gadget_names(reader) == set()
    assert gadget_payloads(reader) == ("", "")


def test_selection_is_per_user_and_drops_stale_names():
    """One reader's selection never leaks to another; removed names are dropped."""
    admin = _member("interface-admin", "gadget-peruser-admin")
    first = _member("user", "gadget-peruser-first")
    second = _member("user", "gadget-peruser-second")
    _script_page(admin)
    _gadget_page(admin, default=False)

    update_preferences(first, gadgets=["Gadget-test", "Gadget-removed"])

    assert selected_gadget_names(first) == {"Gadget-test"}
    assert selected_gadget_names(second) == set()
    assert validate_gadget_selection(["Gadget-removed"]) == []


def test_targets_filter_the_payload():
    """A mobile-only gadget is skipped for a desktop reader and vice versa."""
    admin = _member("interface-admin", "gadget-target-admin")
    reader = _member("user", "gadget-target-reader")
    _script_page(admin)
    _gadget_page(admin, targets=["mobile"])

    assert gadget_payloads(reader, targets={"desktop"})[1] == ""
    assert gadget_payloads(reader, targets={"mobile"})[1] == "window.gadget=1;"


def test_gadget_choices_include_only_valid_definitions():
    """The preference list hides definitions that failed validation."""
    admin = _member("interface-admin", "gadget-choices-admin")
    _script_page(admin)
    _gadget_page(admin)
    make_page(
        title="Djanki:Gadget-broken",
        main="{broken",
        author=admin,
    )

    names = {choice["name"] for choice in gadget_choices()}

    assert names == {"Gadget-test"}


# Page-shell injection


def _body(client: Client, headers: dict[str, str] | None = None) -> str:
    """Return the decoded response body for the home page."""
    return client.get(_page_url(), headers=headers or {}).content.decode()


def test_default_gadget_is_injected_after_common_assets():
    """Gadget CSS/JS follows Common.css/Common.js; content still renders."""
    admin = _member("interface-admin", "gadget-inject-admin")
    reader = _member("user", "gadget-inject-reader")
    make_page(title="Djanki:Common.css", main=".common{}", author=admin)
    make_page(title="Djanki:Common.js", main="window.common=1;", author=admin)
    _script_page(admin, text="window.gadget=1;")
    make_page(title="Djanki:Gadget-test.css", main=".gadget{}", author=admin)
    _gadget_page(
        admin,
        scripts=["Djanki:Gadget-test.js"],
        styles=["Djanki:Gadget-test.css"],
    )
    _home(admin)
    client = Client()
    client.force_login(reader)

    body = _body(client)

    common_style = body.index("<style>.common{}</style>")
    gadget_style = body.index("<style>.gadget{}</style>")
    common_script = body.index("<script>window.common=1;</script>")
    gadget_script = body.index("<script>window.gadget=1;</script>")
    assert common_style < gadget_style < common_script < gadget_script
    assert "Welcome" in body


def test_opt_in_gadget_is_injected_only_after_selection():
    """The shell omits an unselected gadget and includes it after saving."""
    admin = _member("interface-admin", "gadget-shell-admin")
    reader = _member("user", "gadget-shell-reader")
    _script_page(admin)
    _gadget_page(admin, default=False)
    _home(admin)
    client = Client()
    client.force_login(reader)

    assert "window.gadget=1;" not in _body(client)

    update_preferences(reader, gadgets=["Gadget-test"])

    assert "window.gadget=1;" in _body(client)


def test_missing_asset_never_reaches_the_page_shell():
    """An invalid gadget is skipped while the page still renders normally."""
    admin = _member("interface-admin", "gadget-missing-shell-admin")
    reader = _member("user", "gadget-missing-shell-reader")
    _gadget_page(admin, scripts=["Djanki:Gadget-missing.js"])
    _home(admin)
    client = Client()
    client.force_login(reader)

    body = _body(client)

    assert "window.gadget" not in body
    assert "Welcome" in body


def test_mobile_only_gadget_respects_the_user_agent():
    """A mobile user agent receives a mobile-only gadget; desktop does not."""
    admin = _member("interface-admin", "gadget-ua-admin")
    reader = _member("user", "gadget-ua-reader")
    _script_page(admin)
    _gadget_page(admin, targets=["mobile"])
    _home(admin)
    client = Client()
    client.force_login(reader)

    assert "window.gadget=1;" not in _body(client)
    assert "window.gadget=1;" in _body(
        client, {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0)"}
    )


def test_editing_an_asset_invalidates_the_gadget_cache():
    """A namespace-8 write is visible immediately without a restart."""
    admin = _member("interface-admin", "gadget-cache-admin")
    reader = _member("user", "gadget-cache-reader")
    asset = _script_page(admin, text="window.gadget=1;")
    _gadget_page(admin)

    assert gadget_payloads(reader)[1] == "window.gadget=1;"

    asset.refresh_from_db()
    edit_page(
        page_id=asset.pk,
        author=admin,
        base_revid=asset.current_revision_id,
        main="window.gadget=2;",
    )

    assert gadget_payloads(reader)[1] == "window.gadget=2;"


def test_non_gadget_pages_do_not_affect_the_registry():
    """Ordinary namespace-8 messages and content pages are ignored."""
    admin = _member("interface-admin", "gadget-noise-admin")
    make_page(title="Djanki:Common.js", main="window.common=1;", author=admin)
    make_page(title="Djanki:Gadget-test.js", main="window.asset=1;", author=admin)
    make_page(title="Ordinary page", main="Text", author=admin)

    assert gadget_definitions() == ()


# Preferences and special page


def test_preferences_page_saves_the_gadget_selection():
    """The Gadgets section renders choices and persists the checked set."""
    admin = _member("interface-admin", "gadget-prefs-admin")
    reader = _member("user", "gadget-prefs-reader")
    _script_page(admin)
    _gadget_page(admin, default=False)
    client = Client()
    client.force_login(reader)

    page = client.get(reverse("wiki-preferences"), {"section": "gadgets"})
    assert page.status_code == 200
    assert b"Test gadget" in page.content

    response = client.post(
        reverse("wiki-preferences"),
        {"section": "gadgets", "gadgets": ["Gadget-test"]},
    )

    assert response.status_code == 302
    preferences = UserPreferences.objects.get(user=reader)
    assert preferences.gadgets == ["Gadget-test"]


def test_special_gadgets_requires_the_interface_right():
    """An ordinary editor is refused; an interface administrator sees errors."""
    editor = _member("user", "gadget-special-editor")
    admin = _member("interface-admin", "gadget-special-admin")
    make_page(title="Djanki:Gadget-broken", main="{broken", author=admin)

    editor_client = Client()
    editor_client.force_login(editor)
    assert editor_client.get(reverse("wiki-special-gadgets")).status_code == 403

    admin_client = Client()
    admin_client.force_login(admin)
    response = admin_client.get(reverse("wiki-special-gadgets"))

    assert response.status_code == 200
    assert b"Gadget-broken" in response.content
    assert b"Invalid JSON" in response.content


def test_special_index_links_gadgets_for_interface_admins():
    """The special-page index advertises the validator only to interface admins."""
    editor = _member("user", "gadget-index-editor")
    admin = _member("interface-admin", "gadget-index-admin")

    editor_client = Client()
    editor_client.force_login(editor)
    assert "Gadgets" not in editor_client.get(reverse("wiki-special-index")).content.decode()

    admin_client = Client()
    admin_client.force_login(admin)
    assert "Gadgets" in admin_client.get(reverse("wiki-special-index")).content.decode()


def test_gadget_settings_do_not_require_a_new_preference_row():
    """Reading the effective selection without a row keeps the default behaviour."""
    reader = _member("user", "gadget-lazy-row")
    assert not UserPreferences.objects.filter(user=reader).exists()

    assert selected_gadget_names(reader) == set()
    assert not UserPreferences.objects.filter(user=reader).exists()

    get_preferences(reader)
    assert UserPreferences.objects.filter(user=reader).exists()
