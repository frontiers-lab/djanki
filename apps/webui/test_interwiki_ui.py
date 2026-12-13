"""Browser coverage for ``Special:Interwiki`` (ADR 0048)."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.core.models.interwiki import InterwikiPrefix
from apps.core.services.interwiki import add_interwiki_prefix
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "interwiki-ui-reader"):
    """Return an account that may read the wiki but not edit interface text."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_special_index_links_interwiki_only_for_interface_editors(user):
    """The Tools entry is gated by core.edit_interface."""
    manager_body = _login(user).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-interwiki") in manager_body

    reader_body = _login(_reader()).get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-interwiki") not in reader_body


def test_mediawiki_alias_redirects_to_special_interwiki(user):
    """``/wiki/Special:Interwiki`` is a non-permanent redirect to the special page."""
    response = _login(user).get("/wiki/Special:Interwiki")
    assert response.status_code == 302
    assert response.url == reverse("wiki-special-interwiki")


def test_add_update_and_delete_a_prefix(user):
    """POST action=save adds then updates; action=delete removes the row."""
    client = _login(user)
    created = client.post(
        reverse("wiki-special-interwiki"),
        {
            "action": "save",
            "interwiki_prefix": "w",
            "url_template": "https://en.wikipedia.org/wiki/$1",
            "language": "en",
        },
    )
    assert created.status_code == 302
    row = InterwikiPrefix.objects.get(prefix="w")
    assert row.url_template == "https://en.wikipedia.org/wiki/$1"
    assert row.language == "en"
    assert row.created_at is not None

    updated = client.post(
        reverse("wiki-special-interwiki"),
        {
            "action": "save",
            "interwiki_prefix": "W",
            "url_template": "https://en.wikipedia.org/w/index.php?title=$1",
            "language": "en-gb",
            "is_local": "on",
        },
    )
    assert updated.status_code == 302
    row.refresh_from_db()
    assert row.url_template == "https://en.wikipedia.org/w/index.php?title=$1"
    assert row.language == "en-gb"
    assert row.is_local is True

    listing = client.get(reverse("wiki-special-interwiki")).content.decode()
    assert "en.wikipedia.org/w/index.php?title=$1" in listing

    deleted = client.post(
        reverse("wiki-special-interwiki"),
        {"action": "delete", "interwiki_prefix": "w"},
    )
    assert deleted.status_code == 302
    assert not InterwikiPrefix.objects.filter(prefix="w").exists()


def test_reader_can_list_but_cannot_post(user):
    """Read access lists prefixes; every mutation needs core.edit_interface."""
    add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
    )
    reader = _login(_reader())

    listing = reader.get(reverse("wiki-special-interwiki"))
    assert listing.status_code == 200
    body = listing.content.decode()
    assert "en.wikipedia.org/wiki/$1" in body
    assert "Save prefix" not in body
    assert "Delete" not in body

    denied = reader.post(
        reverse("wiki-special-interwiki"),
        {
            "action": "save",
            "interwiki_prefix": "other",
            "url_template": "https://example.org/$1",
        },
    )
    assert denied.status_code == 403
    assert not InterwikiPrefix.objects.filter(prefix="other").exists()


def test_invalid_template_renders_an_error_without_writing(user):
    """The shared URL validation rejects a template without ``$1``."""
    response = _login(user).post(
        reverse("wiki-special-interwiki"),
        {
            "action": "save",
            "interwiki_prefix": "w",
            "url_template": "https://example.org/wiki/",
        },
    )
    assert response.status_code == 200
    assert "must contain $1" in response.content.decode()
    assert not InterwikiPrefix.objects.filter(prefix="w").exists()


def test_page_renders_a_registered_interwiki_link(user):
    """The page render path loads the cached registry map and emits an external link."""
    add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
    )
    make_page(
        title="Interwiki Page",
        main="See [[w:Main Page|Wikipedia]].",
        author=user,
        content_model="wikitext",
    )

    response = _login(user).get(reverse("wiki-page", kwargs={"title": "Interwiki Page"}))
    body = response.content.decode()
    assert 'class="external"' in body
    assert 'rel="nofollow"' in body
    assert "https://en.wikipedia.org/wiki/Main_Page" in body
    assert ">Wikipedia</a>" in body
