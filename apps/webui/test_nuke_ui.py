"""Browser coverage for ``Special:Nuke`` (ADR 0043)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db
NUKE_URL = "/special/nuke/"


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "nuke-ui-reader"):
    """Return an account that may read the wiki but not delete pages."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_special_index_links_nuke_only_for_deleters(user):
    """The Tools entry is gated by core.delete_page."""
    manager_body = _login(user).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-nuke") in manager_body

    reader_body = _login(_reader()).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-nuke") not in reader_body


def test_preview_shows_matches_without_deleting(user):
    """A GET preview lists matching titles and leaves every page in place."""
    first = make_page(title="UI Nuke One", author=user)
    second = make_page(title="UI Nuke Two", author=user)

    response = _login(user).get(
        NUKE_URL,
        {"pattern": "ui nuke", "namespace": "0", "limit": "100"},
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "UI Nuke One" in body
    assert "UI Nuke Two" in body
    assert 'name="page_ids"' in body
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is False
    assert second.is_deleted is False


def test_post_deletes_only_selected_pages(user):
    """``scope=selected`` uses the checked page ids."""
    first = make_page(title="UI Nuke Selected", author=user)
    second = make_page(title="UI Nuke Untouched", author=user)

    response = _login(user).post(
        NUKE_URL,
        {
            "pattern": "UI Nuke",
            "namespace": "0",
            "limit": "100",
            "reason": "selected cleanup",
            "scope": "selected",
            "page_ids": [str(first.pk)],
        },
    )

    assert response.status_code == 200
    assert "Deleted" in response.content.decode()
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is False


def test_post_deletes_all_previewed_pages(user):
    """``scope=all`` deletes every deletable match."""
    first = make_page(title="UI Nuke All One", author=user)
    second = make_page(title="UI Nuke All Two", author=user)

    response = _login(user).post(
        NUKE_URL,
        {
            "pattern": "UI Nuke All",
            "namespace": "0",
            "limit": "100",
            "scope": "all",
        },
    )

    assert response.status_code == 200
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.is_deleted is True
    assert second.is_deleted is True


def test_reader_is_forbidden(user):
    """A reader without core.delete_page cannot preview or delete."""
    page = make_page(title="UI Nuke Forbidden", author=user)
    client = _login(_reader("nuke-ui-forbidden"))

    preview = client.get(NUKE_URL, {"pattern": "UI Nuke", "namespace": "0"})
    delete = client.post(
        NUKE_URL,
        {"pattern": "UI Nuke", "namespace": "0", "scope": "all"},
    )

    assert preview.status_code == 403
    assert delete.status_code == 403
    page.refresh_from_db()
    assert page.is_deleted is False


def test_post_requires_csrf_token(user):
    """The deletion POST is CSRF-protected."""
    page = make_page(title="UI Nuke CSRF", author=user)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    response = client.post(
        NUKE_URL,
        {"pattern": "UI Nuke", "namespace": "0", "scope": "all"},
    )

    assert response.status_code == 403
    page.refresh_from_db()
    assert page.is_deleted is False
