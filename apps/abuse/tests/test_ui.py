"""Browser coverage for ``Special:AbuseFilter`` and its log (ADR 0062)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.abuse.models import AbuseFilter, AbuseFilterLog
from apps.abuse.services.filters import create_abuse_filter
from apps.core.services.pages import edit_page
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _login(user) -> Client:
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "abuse-ui-reader"):
    """Return an account that may read the wiki but not edit interface text."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def _interface_editor(username: str = "abuse-ui-editor"):
    """Return an account with ``core.edit_interface`` but no superuser status."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="interface-admin"))
    return user


def _suppressor(username: str = "abuse-ui-suppressor"):
    """Return an account with ``core.suppress_page`` but no superuser status."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="suppress"))
    return user


def _edit(page, user, main: str) -> None:
    """Edit a page through the ordinary service."""
    page.refresh_from_db(fields=["current_revision", "revision_count"])
    base_revid = page.current_revision_id
    assert base_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=base_revid, main=main)


def test_special_index_links_management_only_for_interface_editors():
    """The definition page is gated; the log entry is visible to readers."""
    manager_body = (
        _login(make_user(username="abuse-index-manager", superuser=True))
        .get(reverse("wiki-special-index"))
        .content.decode()
    )
    assert f'href="{reverse("wiki-special-abuse-filter")}"' in manager_body
    assert f'href="{reverse("wiki-special-abuse-filter-log")}"' in manager_body

    reader_body = _login(_reader()).get(reverse("wiki-special-index")).content.decode()
    assert f'href="{reverse("wiki-special-abuse-filter")}"' not in reader_body
    assert f'href="{reverse("wiki-special-abuse-filter-log")}"' in reader_body


def test_interface_editor_can_create_update_and_toggle():
    """POST save creates, edits and toggles a definition through one form."""
    editor = _interface_editor()
    client = _login(editor)

    created = client.post(
        reverse("wiki-special-abuse-filter"),
        {
            "action": "save",
            "name": "UI filter",
            "description": "First",
            "rule": 'title contains "UI"',
            "actions": "warn,log",
            "warning_message": "Careful",
            "enabled": "on",
        },
    )
    assert created.status_code == 302
    definition = AbuseFilter.objects.get(name="UI filter")
    assert definition.description == "First"
    assert definition.actions == "warn,log"

    updated = client.post(
        reverse("wiki-special-abuse-filter"),
        {
            "action": "save",
            "filter_id": str(definition.pk),
            "name": "UI filter renamed",
            "description": "Second",
            "rule": 'summary contains "x"',
            "actions": "block",
            "warning_message": "",
            "enabled": "on",
        },
    )
    assert updated.status_code == 302
    definition.refresh_from_db()
    assert definition.name == "UI filter renamed"
    assert definition.rule == 'summary contains "x"'

    disabled = client.post(
        reverse("wiki-special-abuse-filter"),
        {"action": "disable", "filter_id": str(definition.pk)},
    )
    assert disabled.status_code == 302
    definition.refresh_from_db()
    assert definition.enabled is False

    enabled = client.post(
        reverse("wiki-special-abuse-filter"),
        {"action": "enable", "filter_id": str(definition.pk)},
    )
    assert enabled.status_code == 302
    definition.refresh_from_db()
    assert definition.enabled is True


def test_definition_page_requires_edit_interface():
    """The whole definition surface is administrative; the log stays readable."""
    create_abuse_filter(
        name="Listed filter",
        rule='title contains "Listed"',
        actions="log",
        actor=make_user(username="abuse-manager", superuser=True),
    )
    reader_client = _login(_reader())

    listing = reader_client.get(reverse("wiki-special-abuse-filter"))
    assert listing.status_code == 403

    denied = reader_client.post(
        reverse("wiki-special-abuse-filter"),
        {
            "action": "save",
            "name": "Denied filter",
            "rule": 'title contains "x"',
            "actions": "log",
        },
    )
    assert denied.status_code == 403
    assert not AbuseFilter.objects.filter(name="Denied filter").exists()
    assert reader_client.get(reverse("wiki-special-abuse-filter-log")).status_code == 200


def test_invalid_rule_renders_an_error_without_writing():
    """Service-side rule validation surfaces on the form."""
    client = _login(_interface_editor())
    response = client.post(
        reverse("wiki-special-abuse-filter"),
        {
            "action": "save",
            "name": "Broken filter",
            "rule": "unknown_function(1)",
            "actions": "log",
        },
    )
    assert response.status_code == 200
    assert "Unknown abuse rule field" in response.content.decode()
    assert not AbuseFilter.objects.filter(name="Broken filter").exists()


def test_log_hides_flagged_rows_from_plain_readers():
    """A ``log:hidden`` row is only rendered for suppression holders."""
    manager = make_user(username="abuse-log-manager", superuser=True)
    page = make_page(title="Hidden Log UI", main="original", author=manager)
    create_abuse_filter(
        name="Hidden log filter",
        rule='added_text contains "secret-spam-token"',
        actions="log:hidden",
        actor=manager,
    )
    _edit(page, manager, "secret-spam-token")

    reader_body = _login(_reader()).get(reverse("wiki-special-abuse-filter-log")).content.decode()
    assert "secret-spam-token" not in reader_body

    suppressor_body = (
        _login(_suppressor()).get(reverse("wiki-special-abuse-filter-log")).content.decode()
    )
    assert "secret-spam-token" in suppressor_body


def test_visible_log_rows_are_listed_and_filterable():
    """Normal rows render for readers and the filter parameter narrows them."""
    manager = make_user(username="abuse-log-manager-2", superuser=True)
    page = make_page(title="Visible Log UI", main="original", author=manager)
    definition = create_abuse_filter(
        name="Visible log filter",
        rule='added_text contains "visible-spam-token"',
        actions="log",
        actor=manager,
    )
    _edit(page, manager, "visible-spam-token")

    client = _login(_reader())
    body = client.get(reverse("wiki-special-abuse-filter-log")).content.decode()
    assert "visible-spam-token" in body

    filtered = client.get(
        reverse("wiki-special-abuse-filter-log"),
        {"filter": str(definition.pk)},
    ).content.decode()
    assert "visible-spam-token" in filtered

    other = AbuseFilter.objects.create(
        name="Other filter",
        rule='title contains "none"',
        actions="log",
    )
    empty = client.get(
        reverse("wiki-special-abuse-filter-log"),
        {"filter": str(other.pk)},
    ).content.decode()
    assert "visible-spam-token" not in empty


def test_log_is_append_only():
    """Rows reject updates and deletes at the model API."""
    manager = make_user(username="abuse-append-only", superuser=True)
    definition = create_abuse_filter(
        name="Append filter",
        rule='title contains "Append"',
        actions="log",
        actor=manager,
    )
    page = make_page(title="Append Page", main="original", author=manager)
    _edit(page, manager, "changed")
    entry = AbuseFilterLog.objects.create(
        filter=definition,
        filter_name=definition.name,
        action="log",
        matched_rule=definition.rule,
        page_id=page.pk,
    )

    entry.action = "changed"
    with pytest.raises(RuntimeError):
        entry.save()
    with pytest.raises(RuntimeError):
        entry.delete()
