"""Browser coverage for ``Special:ReplaceText`` (ADR 0066)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import Client
from django.urls import reverse

from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
REPLACE_URL = "/special/replace-text/"
User = get_user_model()


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _editor(username: str = "replace-ui-editor"):
    """Return an account in the standard user group, which may edit pages."""
    account = make_user(username=username)
    account.groups.add(Group.objects.get(name="user"))
    return account


def _reader(username: str = "replace-ui-reader"):
    """Return an authenticated account that may read but not edit."""
    account = make_user(username=username)
    account.user_permissions.add(
        Permission.objects.get(content_type__app_label="core", codename="read")
    )
    return User.objects.get(pk=account.pk)


def test_special_index_links_replace_text_only_for_editors(user):
    """The Tools entry is gated by core.edit_page."""
    editor_body = _login(_editor()).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-replace-text") in editor_body

    reader_body = _login(_reader()).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-replace-text") not in reader_body


def test_dry_run_preview_writes_nothing(user):
    """A checked dry-run renders matches and leaves the page untouched."""
    page = make_page(title="UI Replace Preview", main="old token", author=user)

    response = _login(_editor()).post(
        REPLACE_URL,
        {
            "search": "token",
            "replacement": "new",
            "namespace": "",
            "dry_run": "on",
            "limit": "100",
        },
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "UI Replace Preview" in body
    assert "token" in body
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "old token"


def test_apply_rewrites_matching_pages_and_reports_results(user):
    """An unchecked dry run applies the replacement and renders per-page results."""
    page = make_page(title="UI Replace Apply", main="old token", author=user)

    response = _login(_editor()).post(
        REPLACE_URL,
        {
            "search": "token",
            "replacement": "new",
            "namespace": "",
            "summary": "bulk replace",
            "limit": "100",
        },
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "Updated" in body
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "old new"
    revision = page.current_revision
    assert revision is not None
    assert revision.comment == "bulk replace"


def test_reader_without_edit_right_is_forbidden(user):
    """Preview and apply both require the global edit right."""
    page = make_page(title="UI Replace Forbidden", main="token", author=user)
    client = _login(_reader())

    preview = client.post(REPLACE_URL, {"search": "token", "dry_run": "on"})
    apply = client.post(REPLACE_URL, {"search": "token", "replacement": "new"})

    assert preview.status_code == 403
    assert apply.status_code == 403
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "token"


def test_post_requires_csrf_token(user):
    """The replacement POST is CSRF-protected."""
    page = make_page(title="UI Replace CSRF", main="token", author=user)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    response = client.post(
        REPLACE_URL,
        {"search": "token", "replacement": "new"},
    )

    assert response.status_code == 403
    page.refresh_from_db()
    assert page.latest_slots["main"].text == "token"
