"""Regression tests for issue #26 (destructive/misleading UI behaviour)."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.core.constants import SlotRole
from apps.core.exceptions import PermissionDenied
from apps.core.models.protection import PageProtection
from apps.core.namespaces import FILE, TEMPLATE
from apps.core.permissions import can
from apps.core.services.pages import edit_page
from apps.core.services.protection import protect_page
from apps.core.services.revisions import get_revision_state
from apps.core.services.xml_export import select_export_pages
from apps.file.services.description import description_page, description_properties
from apps.file.services.files import move_file, upload_file
from apps.interface.constants import RESERVED_MESSAGE_KEYS
from apps.interface.services.messages import invalidate_interface_cache, site_asset
from apps.interface.services.sidebar import sidebar_status
from apps.template.services.templatedata import parse_templatedata
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _login(account) -> Client:
    """Return a browser client signed in as ``account``."""
    client = Client()
    client.force_login(account)
    return client


def _member(username: str, *groups: str):
    """Return an account in the named seeded groups."""
    account = make_user(username=username)
    for name in groups:
        account.groups.add(Group.objects.get(name=name))
    return account


def _properties(page) -> dict:
    """Return a page's current properties object."""
    page.refresh_from_db()
    revision = page.current_revision
    assert revision is not None
    return get_revision_state(revision)[SlotRole.PROPERTIES].as_json()


def _local(value) -> str:
    """Format a datetime for a ``datetime-local`` input."""
    return timezone.localtime(value).strftime("%Y-%m-%dT%H:%M")


# 1. Protection form -------------------------------------------------------


def test_protect_form_preserves_cascade_delete_and_differing_expiries(user):
    """Saving the form must not clear cascade, delete rows or other expiries."""
    page = make_page(title="Guarded", main="Text", author=user)
    edit_expiry = timezone.now() + timedelta(days=2)
    delete_expiry = timezone.now() + timedelta(days=5)
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "sysop", "move": "autoconfirmed", "delete": "sysop"},
        expiries={"edit": edit_expiry, "move": None, "delete": delete_expiry},
        cascades={"edit": True, "move": False, "delete": False},
        base_revid=page.current_revision_id,
    )
    client = _login(user)

    form_page = client.get("/protect/Guarded")
    body = form_page.content.decode()
    assert form_page.status_code == 200
    assert 'name="delete_level"' in body
    assert 'name="edit_cascade"' in body
    assert 'name="delete_expires"' in body

    page.refresh_from_db()
    response = client.post(
        "/protect/Guarded",
        {
            "base_revid": page.current_revision_id,
            "edit_level": "autoconfirmed",
            "edit_expires": _local(edit_expiry),
            "edit_cascade": "on",
            "move_level": "autoconfirmed",
            "move_expires": "",
            "delete_level": "sysop",
            "delete_expires": _local(delete_expiry),
            "create_level": "open",
            "create_expires": "",
            "reason": "tweak edit only",
        },
    )
    assert response.status_code == 302
    rows = {row.action: row for row in PageProtection.objects.filter(page=page)}
    assert rows["edit"].level == "autoconfirmed"
    assert rows["edit"].cascade is True
    assert rows["edit"].expires_at is not None
    assert abs((rows["edit"].expires_at - edit_expiry).total_seconds()) < 120
    assert rows["move"].level == "autoconfirmed"
    assert rows["move"].expires_at is None
    assert rows["delete"].level == "sysop"
    assert rows["delete"].expires_at is not None
    assert abs((rows["delete"].expires_at - delete_expiry).total_seconds()) < 120


# 2. Category footer with sort_key ----------------------------------------


def test_category_footer_shows_sort_key_categories(user):
    """A {title, sort_key} category entry still links from the page footer."""
    make_page(
        title="Sorted Page",
        main="Body",
        author=user,
        # sort-key object entries are valid properties; the factory type is narrower
        categories=[{"title": "Sorted Cat", "sort_key": "Zzz"}],  # type: ignore[list-item]
    )
    response = _login(user).get("/wiki/Sorted_Page")
    body = response.content.decode()
    assert response.status_code == 200
    assert "Sorted Cat" in body
    assert "Category:Sorted" in body


# 3. Properties save preservation ------------------------------------------


def test_properties_save_preserves_non_string_infobox_and_file_extras(user):
    """Non-string infobox values and extra file metadata survive a save."""
    page = make_page(
        title="Data.txt",
        namespace=FILE,
        main="Description",
        author=user,
        infobox={"count": 3, "flag": True, "tags": ["a"], "name": "old"},
        file={
            "description": "d",
            "license": "CC0",
            "author": "a",
            "source": "s",
            "extra": "keep-me",
            "nested": {"x": 1},
        },
    )
    client = _login(user)
    form_page = client.get("/properties/File:Data.txt")
    assert "keep-me" not in form_page.content.decode()  # not an editable field
    assert "count" in form_page.content.decode()  # shown read-only

    response = client.post(
        "/properties/File:Data.txt",
        {
            "base_revid": page.current_revision_id,
            "description": "d2",
            "license": "CC0",
            "author": "a",
            "source": "s",
            "default_sort_key": "",
            "alias": [""],
            "category": [""],
            "category_sort_key": [""],
            "infobox_key": ["name", ""],
            "infobox_value": ["new", ""],
            "comment": "edit properties",
        },
    )
    assert response.status_code == 302
    properties = _properties(page)
    assert properties["infobox"] == {
        "count": 3,
        "flag": True,
        "tags": ["a"],
        "name": "new",
    }
    assert properties["file"]["description"] == "d2"
    assert properties["file"]["extra"] == "keep-me"
    assert properties["file"]["nested"] == {"x": 1}


# 4. Diff shows every slot ---------------------------------------------------


def test_diff_shows_properties_only_change(user):
    """A properties-only edit is visible in the diff, not 'no difference'."""
    page = make_page(title="Diff Props", main="Same", author=user, categories=["Before"])
    first = page.current_revision_id
    assert first is not None
    properties = _properties(page)
    properties["categories"] = ["After"]
    second = edit_page(
        page_id=page.pk, author=user, base_revid=first, properties=properties
    ).value.pk

    response = _login(user).get("/wiki/Diff_Props", {"diff": "prev", "oldid": str(second)})
    body = response.content.decode()
    assert response.status_code == 200
    assert "properties" in body
    assert "categories" in body
    assert "Before" in body
    assert "After" in body


# 6. Upload categories + version metadata ------------------------------------


def _upload(account, name: str, content: bytes, **kwargs):
    """Upload one file through the service."""
    return upload_file(
        uploaded_file=SimpleUploadedFile(name, content),
        author=account,
        title=name,
        **kwargs,
    ).value


def test_upload_remove_category_and_version_metadata(user, settings, tmp_path):
    """Remove checkboxes apply, and new-version metadata updates the page."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(
        user,
        "Pic.txt",
        b"one",
        description="first",
        license="CC0",
        categories=["Keep Cat", "Drop Cat"],
    )
    page = description_page(record.title)
    assert page is not None
    assert description_properties(record)["categories"] == ["Keep Cat", "Drop Cat"]

    client = _login(user)
    form_page = client.get("/upload/", {"title": "File:Pic.txt"})
    assert "Keep Cat" in form_page.content.decode()  # preloaded for editing

    response = client.post(
        "/upload/",
        {
            "title": "Pic.txt",
            "base_revision": record.current_revision_id,
            "description": "second",
            "license": "MIT",
            "author": "",
            "source": "",
            "comment": "new version",
            "category": ["Keep Cat", "Drop Cat", ""],
            "remove_category": ["1"],
            "file": SimpleUploadedFile("Pic.txt", b"two"),
        },
    )
    assert response.status_code == 302
    record.refresh_from_db()
    properties = description_properties(record)
    assert properties["categories"] == ["Keep Cat"]
    assert properties["file"]["description"] == "second"
    assert properties["file"]["license"] == "MIT"


def test_version_upload_metadata_via_service_updates_existing_page(user, settings, tmp_path):
    """Service-level version uploads merge metadata instead of ignoring it."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "Svc.txt", b"one", description="first", license="CC0")
    record = _upload(
        user,
        "Svc.txt",
        b"two",
        base_revision=record.current_revision_id,
        license="MIT",
    )
    properties = description_properties(record)
    assert properties["file"]["license"] == "MIT"
    assert properties["file"]["description"] == "first"  # not blanked


# 7. TemplateData -------------------------------------------------------------


def test_templatedata_typed_default_format_maps_suggestedvalues(user):
    """Defaults keep JSON types; format/maps/suggestedvalues edit and show."""
    block = (
        "<templatedata>"
        + json.dumps(
            {
                "description": "Card",
                "format": "block",
                "maps": {"wikidata": {"params": {"title": "P1476"}}},
                "params": {
                    "count": {
                        "type": "number",
                        "default": 0,
                        "suggestedvalues": ["1", "2"],
                    },
                    "flag": {"type": "boolean", "default": False},
                    "mode": {
                        "type": "string",
                        "default": "0",
                        "suggestedvalues": [{"value": "a", "label": "Alpha"}],
                    },
                },
                "paramOrder": ["count", "flag", "mode"],
            }
        )
        + "</templatedata>\nBody"
    )
    page = make_page(title="Typed", namespace=TEMPLATE, main=block, author=user)
    client = _login(user)

    summary = client.get("/wiki/Template:Typed").content.decode()
    assert "Default: 0" in summary
    assert "Default: false" in summary
    assert "Alpha" in summary
    assert "Format: block" in summary
    assert "wikidata" in summary

    editor = client.get("/templatedata/Template:Typed").content.decode()
    assert 'name="format"' in editor
    assert 'name="maps"' in editor
    assert 'name="param_suggestedvalues"' in editor
    assert 'name="param_default_type"' in editor

    response = client.post(
        "/templatedata/Template:Typed",
        {
            "base_revid": page.current_revision_id,
            "description": "Card",
            "format": "inline",
            "maps": json.dumps({"wikidata": {"params": {"count": "P1103"}}}),
            "param_name": ["count", "flag", "mode"],
            "param_label": ["", "", ""],
            "param_type": ["number", "boolean", "string"],
            "param_description": ["", "", ""],
            "param_default": ["5", "true", "0"],
            "param_default_type": ["number", "boolean", "string"],
            "param_example": ["", "", ""],
            "param_aliases": ["", "", ""],
            "param_suggestedvalues": ["1\n2\n3", "", '[{"value": "b", "label": "Beta"}]'],
            "comment": "typed",
        },
    )
    assert response.status_code == 302
    page.refresh_from_db()
    revision = page.current_revision
    assert revision is not None
    parsed = parse_templatedata(get_revision_state(revision)[SlotRole.MAIN].text)
    assert parsed is not None
    assert parsed["format"] == "inline"
    assert parsed["maps"] == {"wikidata": {"params": {"count": "P1103"}}}
    assert parsed["params"]["count"]["default"] == 5
    assert isinstance(parsed["params"]["count"]["default"], int)
    assert parsed["params"]["count"]["suggestedvalues"] == ["1", "2", "3"]
    assert parsed["params"]["flag"]["default"] is True
    assert parsed["params"]["mode"]["default"] == "0"
    assert parsed["params"]["mode"]["suggestedvalues"] == [{"value": "b", "label": "Beta"}]


# 8. Fake entry points ----------------------------------------------------------


def test_common_json_is_not_a_site_asset(user):
    """Common.json has no consumer and is not presented as an injected asset."""
    assert "Common.json" not in RESERVED_MESSAGE_KEYS
    body = _login(user).get(reverse("wiki-special-all-messages")).content.decode()
    assert "Djanki:Common.json" not in body


def test_broken_sidebar_is_reported_not_silently_active(user):
    """AllMessages reports an invalid Sidebar instead of claiming it supplies nav."""
    make_page(
        title="Djanki:Sidebar",
        main="plain text\nno headings at all",
        author=user,
    )
    invalidate_interface_cache()
    status = sidebar_status()
    assert status["state"] in {"invalid", "no_links"}
    body = _login(user).get(reverse("wiki-special-all-messages")).content.decode()
    assert "supplies the navigation" not in body
    assert "built-in navigation is used" in body


def test_purge_invalidates_interface_cache(user):
    """Purge bumps the interface cache generation so stale assets rebuild."""
    make_page(title="Purge Target", main="body", author=user)
    make_page(title="Djanki:Common.css", main="body{color:red}", author=user)
    invalidate_interface_cache()
    assert site_asset("Common.css") == "body{color:red}"
    # Simulate a stale cached generation by checking the version moves.
    from django.core.cache import cache

    from apps.interface.services.messages import CACHE_VERSION_KEY

    before = cache.get(CACHE_VERSION_KEY, 0)
    response = _login(user).post("/special/purge/", {"title": "Purge Target"})
    assert response.status_code == 200
    assert "caches were invalidated" in response.content.decode()
    assert cache.get(CACHE_VERSION_KEY, 0) != before


# 9. Random-in-category + page-info ----------------------------------------------


def test_random_in_category_bare_link_shows_picker(user):
    """The bare link renders a category picker instead of 404ing."""
    make_page(title="Member Page", main="x", author=user, categories=["Pick Cat"])
    client = _login(user)
    picker = client.get("/special/random-in-category/")
    assert picker.status_code == 200
    assert "Pick Cat" in picker.content.decode()
    jumped = client.get("/special/random-in-category/", {"category": "Pick Cat"})
    assert jumped.status_code == 302
    assert "Member_Page" in jumped["Location"]
    missing = client.get("/special/random-in-category/", {"category": "Nope Cat"})
    assert missing.status_code == 404
    assert "No visible page" in missing.content.decode()


def test_page_info_open_page_keeps_namespace(user):
    """Open page from page-info points at the namespaced title."""
    make_page(title="InfoCard", namespace=TEMPLATE, main="x", author=user)
    response = _login(user).get("/special/page-info/", {"title": "Template:InfoCard"})
    body = response.content.decode()
    assert response.status_code == 200
    assert "/wiki/Template:InfoCard" in body


# 10. Permission semantics ---------------------------------------------------------


def test_move_file_permission_actually_gates_file_moves(user, settings, tmp_path):
    """file.move_file assignment controls moving; move_page alone does not."""
    settings.MEDIA_ROOT = str(tmp_path)
    record = _upload(user, "MoveMe.txt", b"data", description="d")
    mover = _member("file-mover", "user")
    # The seeded user group carries file.move_file; remove it to prove the gate.
    mover.groups.clear()
    mover.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="read"),
        Permission.objects.get(content_type__app_label="core", codename="edit_page"),
        Permission.objects.get(content_type__app_label="core", codename="move_page"),
    )
    mover = type(mover).objects.get(pk=mover.pk)
    assert can(mover, "move") is True
    assert can(mover, "move_file") is False
    with pytest.raises(PermissionDenied):
        move_file(file_id=record.pk, new_title="Moved.txt", author=mover)
    mover.user_permissions.add(
        Permission.objects.get(content_type__app_label="file", codename="move_file")
    )
    mover = type(mover).objects.get(pk=mover.pk)
    moved = move_file(file_id=record.pk, new_title="Moved.txt", author=mover).value
    assert moved.title == "Moved.txt"


def test_export_permission_actually_gates_export(user):
    """core.export_data assignment controls exporting."""
    make_page(title="Exportable", main="x", author=user)
    reader = _member("export-reader", "user")
    assert can(reader, "export") is False
    with pytest.raises(PermissionDenied):
        select_export_pages(user=reader, titles=["Exportable"])
    assert _login(reader).get("/special/export/").status_code == 403
    reader.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="export_data")
    )
    reader = type(reader).objects.get(pk=reader.pk)
    selection = select_export_pages(user=reader, titles=["Exportable"])
    assert [page.primary_title for page in selection.pages] == ["Exportable"]
    assert _login(reader).get("/special/export/").status_code == 200


def test_maintenance_needs_its_own_permission_and_directory_is_hidden(user):
    """Maintenance no longer borrows import; readers do not see the directory."""
    reader = _member("maint-reader", "user")
    importer = _member("maint-importer", "user")
    importer.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="import_data")
    )
    for account in (reader, importer):
        client = _login(account)
        assert client.get("/special/maintenance/").status_code == 403
        assert (
            client.post(
                "/special/maintenance/rebuild-link-bindings/", {"mode": "check"}
            ).status_code
            == 403
        )
        index = client.get("/special/").content.decode()
        assert "Maintenance actions" not in index
    sysop = _member("maint-sysop", "sysop")
    client = _login(sysop)
    assert client.get("/special/maintenance/").status_code == 200
    assert "Maintenance actions" in client.get("/special/").content.decode()
