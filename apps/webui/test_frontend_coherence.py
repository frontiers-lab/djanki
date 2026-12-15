"""Regression tests for the frontend coherence pass (ADR 0077)."""

from pathlib import Path

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db

STATIC = Path(__file__).resolve().parent / "static" / "webui"


def test_editor_sees_create_page_entry(user):
    """A non-superuser editor gets the header/sidebar create entry.

    The gate used to check ``perms.core.edit`` — a permission that does not
    exist — so only superusers ever saw it.
    """
    make_page(title="Main Page", main="Hello", author=user)
    editor = make_user(username="editor")
    editor.groups.add(Group.objects.get(name="user"))
    assert editor.has_perm("core.edit_page")
    assert not editor.is_superuser

    client = Client()
    client.force_login(editor)
    response = client.get("/wiki/Main_Page")

    assert response.status_code == 200
    assert b"header-create" in response.content
    assert b'href="/new/"' in response.content


def test_stylesheet_declares_self_hosted_fonts():
    """The shipped variable fonts are declared, not silently unused."""
    css = (STATIC / "djanki.css").read_text(encoding="utf-8")
    assert "@font-face" in css
    assert "literata-roman.woff2" in css
    assert "schibsted-roman.woff2" in css
    for font in (
        "literata-roman.woff2",
        "literata-italic.woff2",
        "schibsted-roman.woff2",
    ):
        assert (STATIC / "fonts" / font).exists()


def test_stylesheet_covers_previously_unstyled_classes():
    """Template classes that had no rules now have them."""
    css = (STATIC / "djanki.css").read_text(encoding="utf-8")
    for selector in (
        ".field__help",
        ".chip-list",
        ".chip--tag",
        ".stack-form",
        ".message--error",
        ".rc-table",
        ".search-suggest",
        ".prose table",
    ):
        assert selector in css, selector


def test_base_template_references_favicon(user):
    """Pages reference the SVG favicon instead of 404ing."""
    make_page(title="Main Page", main="Hello", author=user)
    response = Client().get("/wiki/Main_Page")
    assert b"webui/favicon.svg" in response.content
    assert (STATIC / "favicon.svg").exists()
