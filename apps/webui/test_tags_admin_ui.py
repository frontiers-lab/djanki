"""Browser coverage for ``Special:Tags`` (ADR 0034)."""

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.core.models.tag import ChangeTag
from apps.core.services.pages import create_page
from apps.core.services.tags import define_change_tag, set_change_tag_active
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "tag-ui-reader"):
    """Return an account that may read the wiki but not manage tags."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_special_index_links_tags_only_for_managers(user):
    """The Tools entry is gated by core.manage_change_tags."""
    manager = _login(user)
    manager_body = manager.get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-tags") in manager_body

    reader = _login(_reader())
    reader_body = reader.get(reverse("wiki-special-index")).content.decode()
    assert reverse("wiki-special-tags") not in reader_body


def test_mediawiki_alias_redirects_to_special_tags(user):
    """``/wiki/Special:Tags`` is a non-permanent redirect to the special page."""
    response = _login(user).get("/wiki/Special:Tags")
    assert response.status_code == 302
    assert response.url == reverse("wiki-special-tags")


def test_list_shows_metadata_counts_and_filters(user):
    """The listing renders name, metadata, state, usage, definer and time."""
    define_change_tag(
        name="ui-listed",
        display_name="Listed",
        description="Visible tag",
        actor=user,
    )
    define_change_tag(name="ui-hidden", actor=user)
    set_change_tag_active(name="ui-hidden", active=False, actor=user)
    create_page(
        title="UI Tagged Count",
        main_content="body",
        author=user,
        tags=["ui-listed"],
    )

    body = _login(user).get(reverse("wiki-special-tags")).content.decode()
    assert "ui-listed" in body
    assert "Listed" in body
    assert "Visible tag" in body
    assert user.username in body
    assert ">1<" in body

    inactive = _login(user).get(
        reverse("wiki-special-tags"),
        {"q": "ui-hidden", "active": "0"},
    )
    filtered = inactive.content.decode()
    assert "ui-hidden" in filtered
    assert "ui-listed" not in filtered


def test_define_and_update_tag_via_form(user):
    """POST action=define creates and then updates a tag, with a success message."""
    client = _login(user)
    created = client.post(
        reverse("wiki-special-tags"),
        {
            "action": "define",
            "name": "ui-defined",
            "display_name": "Defined",
            "description": "First",
        },
    )
    assert created.status_code == 302
    tag = ChangeTag.objects.get(name="ui-defined")
    assert tag.display_name == "Defined"
    assert tag.defined_by == user

    updated = client.post(
        reverse("wiki-special-tags"),
        {
            "action": "define",
            "name": "ui-defined",
            "display_name": "Defined again",
            "description": "",
        },
    )
    assert updated.status_code == 302
    tag.refresh_from_db()
    assert tag.display_name == "Defined again"
    assert tag.description == "First"

    rendered = client.get(reverse("wiki-special-tags")).content.decode()
    assert "The tag was saved." in rendered


def test_activation_and_deactivation_via_form(user):
    """Per-row POSTs toggle the flag without removing the registry row."""
    define_change_tag(name="ui-toggle", actor=user)
    client = _login(user)

    off = client.post(
        reverse("wiki-special-tags"),
        {"action": "deactivate", "name": "ui-toggle", "active": "0"},
    )
    assert off.status_code == 302
    assert ChangeTag.objects.get(name="ui-toggle").active is False

    on = client.post(
        reverse("wiki-special-tags"),
        {"action": "activate", "name": "ui-toggle", "active": "1"},
    )
    assert on.status_code == 302
    assert ChangeTag.objects.get(name="ui-toggle").active is True


def test_invalid_tag_name_renders_an_error_without_writing(user):
    """The shared slug validation rejects an invalid name in the browser."""
    response = _login(user).post(
        reverse("wiki-special-tags"),
        {"action": "define", "name": "not a slug", "display_name": "", "description": ""},
    )
    assert response.status_code == 200
    assert "Use 1–64 ASCII letters" in response.content.decode()
    assert not ChangeTag.objects.filter(name="not a slug").exists()


def test_reader_can_list_but_cannot_post(user):
    """Read access may list tags; every mutation needs core.manage_change_tags."""
    define_change_tag(name="ui-reader-visible", actor=user)
    reader = _login(_reader())

    listing = reader.get(reverse("wiki-special-tags"))
    assert listing.status_code == 200
    assert "ui-reader-visible" in listing.content.decode()
    assert "Save tag" not in listing.content.decode()

    denied = reader.post(
        reverse("wiki-special-tags"),
        {"action": "define", "name": "ui-denied", "display_name": "", "description": ""},
    )
    assert denied.status_code == 403
    assert not ChangeTag.objects.filter(name="ui-denied").exists()


def test_post_requires_csrf(user):
    """A cross-site POST without the CSRF token is rejected."""
    client = _login(user)
    client.get(reverse("wiki-special-tags"))

    unguarded = Client(enforce_csrf_checks=True)
    unguarded.force_login(user)
    response = unguarded.post(
        reverse("wiki-special-tags"),
        {"action": "define", "name": "ui-csrf", "display_name": "", "description": ""},
    )
    assert response.status_code == 403
    assert not ChangeTag.objects.filter(name="ui-csrf").exists()

    token = client.cookies["csrftoken"].value
    guarded = Client(enforce_csrf_checks=True)
    guarded.cookies["csrftoken"] = token
    guarded.force_login(user)
    allowed = guarded.post(
        reverse("wiki-special-tags"),
        {
            "action": "define",
            "name": "ui-csrf",
            "display_name": "",
            "description": "",
            "csrfmiddlewaretoken": token,
        },
        HTTP_X_CSRFTOKEN=token,
    )
    assert allowed.status_code == 302
    assert ChangeTag.objects.filter(name="ui-csrf").exists()


def test_tag_list_query_budget(user, django_assert_num_queries):
    """The listing does not count revisions per tag row."""
    define_change_tag(name="ui-budget-a", actor=user)
    client = _login(user)
    client.get(reverse("wiki-special-tags"))  # warm session/request state

    # 8 = the listing's 6 plus one unread-notification count and one gadget
    # selection read from the shared context processors; still constant per page.
    with django_assert_num_queries(8):
        first = client.get(reverse("wiki-special-tags"))
    assert first.status_code == 200

    for index in range(10):
        define_change_tag(name=f"ui-budget-{index:03d}", actor=user)
    with django_assert_num_queries(8):
        second = client.get(reverse("wiki-special-tags"))
    assert second.status_code == 200
