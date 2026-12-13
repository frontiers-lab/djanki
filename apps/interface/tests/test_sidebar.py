"""Tests for the editable ``Djanki:Sidebar`` navigation (ADR 0076)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from django.contrib.auth.models import Group
from django.test import RequestFactory
from django.urls import reverse
from django.urls.resolvers import ResolverMatch

from apps.core.namespaces import MEDIAWIKI
from apps.core.services.pages import edit_page
from apps.interface.services.messages import clear_interface_cache
from apps.interface.services.sidebar import (
    MAX_LINKS_PER_GROUP,
    NavGroup,
    NavItem,
    ParsedSidebar,
    build_sidebar_navigation,
    parse_sidebar,
    with_active_items,
)
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_sidebar_cache():
    """Isolate the process-wide interface and sidebar caches between tests."""
    clear_interface_cache()
    yield
    clear_interface_cache()


def _admin(username: str = "sidebar-admin"):
    """Create a superuser who can author interface pages."""
    return make_user(username=username, superuser=True, is_staff=True)


def _interface_admin(username: str = "sidebar-interface-admin"):
    """Create a user holding the seeded interface-admin group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="interface-admin"))
    return user


def _member(group_name: str, username: str):
    """Create a user in one seeded group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name=group_name))
    return user


def _request(path: str, url_name: str = "", title: str | None = None):
    """Return a request with a resolver match suitable for active-state checks."""
    request = RequestFactory().get(path)
    request.resolver_match = cast(
        ResolverMatch,
        SimpleNamespace(
            url_name=url_name,
            kwargs={"title": title} if title is not None else {},
        ),
    )
    return request


def _base_revid(page) -> int:
    """Return a page's current revid, asserting the factory invariants."""
    revid = page.current_revision_id
    assert revid is not None
    return revid


def _nav_item(
    label: str,
    url: str,
    *,
    kind: str = "page",
    namespace: int = 0,
    key: str = "",
) -> NavItem:
    """Build one cached navigation item for active-state tests."""
    return {
        "label": label,
        "url": url,
        "icon": "",
        "kind": kind,
        "namespace": namespace,
        "key": key,
        "active": False,
    }


def test_parser_reads_groups_links_icons_and_comments():
    """Comments, blank lines, headings and optional icons parse in order."""
    parsed = parse_sidebar("""
        # a comment
        <!-- hidden entirely -->

        * Explore
        ** Main page|Main Page
        ** Recent changes|Special:RecentChanges|clock

        * Tools
        ** Search|https://example.com/search|search
        """)

    assert parsed.is_valid
    assert [group.heading for group in parsed.groups] == ["Explore", "Tools"]
    assert [item.label for item in parsed.groups[0].items] == [
        "Main page",
        "Recent changes",
    ]
    assert parsed.groups[0].items[1].icon == "clock"
    assert parsed.groups[1].items[0].target == "https://example.com/search"


def test_parser_skips_malformed_lines_but_keeps_valid_ones():
    """A bad line is skipped without discarding the rest of the sidebar."""
    parsed = parse_sidebar("""* Explore
*** too deep|Main Page
** Missing separator
** only-one-field
** |No label
** No target|
** Label|Target|clock|extra
** Good|Special:Search
""")

    assert parsed.is_valid
    assert [(item.label, item.target) for item in parsed.groups[0].items] == [
        ("Good", "Special:Search")
    ]
    assert len(parsed.errors) >= 5


def test_parser_rejects_empty_and_over_capacity_sidebars():
    """Empty text and hard capacity overflows are not usable navigation."""
    assert parse_sidebar("").is_valid is False
    assert parse_sidebar("# comments only\n\n").is_valid is False

    too_many_in_group = "\n".join(
        ["* Explore"] + [f"** Link {index}|Main Page" for index in range(MAX_LINKS_PER_GROUP + 1)]
    )
    parsed = parse_sidebar(too_many_in_group)
    assert parsed.is_valid is False
    assert parsed.overflow is True


def test_internal_aliases_urls_and_special_pages_resolve():
    """Page titles, aliases, absolute/relative URLs and Special: names resolve."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)
    make_page(title="Alias Target", aliases=["Home Alias"], main="Alias", author=admin)
    make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main="""* Navigation
** Home|Main Page
** Aliased|Home Alias
** External|https://example.com/search?a=1&b=2
** Relative|/special/
** Recent|Special:RecentChanges
** Random|Special:RandomPage
""",
        author=admin,
    )

    groups = build_sidebar_navigation()

    assert groups is not None
    items = {item["label"]: item for item in groups[0]["items"]}
    assert items["Home"]["url"] == reverse("wiki-page", kwargs={"title": "Main Page"})
    assert items["Home"]["kind"] == "page"
    assert items["Aliased"]["url"] == reverse("wiki-page", kwargs={"title": "Alias Target"})
    assert items["External"]["url"] == "https://example.com/search?a=1&b=2"
    assert items["External"]["kind"] == "url"
    assert items["Relative"]["url"] == "/special/"
    assert items["Recent"]["url"] == reverse("wiki-recent-changes")
    assert items["Random"]["url"] == reverse("wiki-special-random")


def test_invalid_targets_are_skipped():
    """Missing pages, executable schemes, unknown Special: pages and bad URLs drop out."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)
    make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main="""* Navigation
** Missing|No Such Page
** Script|javascript:alert(1)
** Unknown special|Special:DefinitelyNotAPage
** Protocol relative|//evil.example/x
** Malformed URL|http://[::1
** Good|Main Page
""",
        author=admin,
    )

    groups = build_sidebar_navigation()

    assert groups is not None
    assert [item["label"] for item in groups[0]["items"]] == ["Good"]


def test_sidebar_falls_back_when_absent_empty_or_invalid():
    """No usable page means the caller receives ``None`` for the static fallback."""
    assert build_sidebar_navigation() is None

    admin = _admin()
    make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main="* Heading only\n# no links",
        author=admin,
    )
    assert build_sidebar_navigation() is None

    invalid = parse_sidebar("plain text\nno headings")
    assert isinstance(invalid, ParsedSidebar)
    assert invalid.is_valid is False


def test_active_state_marks_pages_and_special_pages():
    """The current page and current special route are marked, external links are not."""
    groups: list[NavGroup] = [
        {
            "heading": "Navigation",
            "items": [
                _nav_item(
                    "Home", reverse("wiki-page", kwargs={"title": "Main Page"}), key="main page"
                ),
                _nav_item("Recent", reverse("wiki-recent-changes"), kind="special", namespace=-1),
                _nav_item("External", "https://example.com/x", kind="url", namespace=-1),
            ],
        }
    ]

    page_active = with_active_items(
        groups,
        _request("/wiki/Main%20Page", url_name="wiki-page", title="Main Page"),
    )
    assert page_active[0]["items"][0]["active"] is True
    assert page_active[0]["items"][1]["active"] is False

    special_active = with_active_items(
        groups,
        _request("/recent-changes/", url_name="wiki-recent-changes"),
    )
    assert special_active[0]["items"][1]["active"] is True
    assert special_active[0]["items"][2]["active"] is False


def test_sidebar_cache_invalidates_on_interface_write():
    """Editing ``Djanki:Sidebar`` replaces the parsed navigation without a restart."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)
    page = make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main="* Navigation\n** Home|Main Page",
        author=admin,
    )

    groups = build_sidebar_navigation()
    assert groups is not None
    assert groups[0]["items"][0]["label"] == "Home"

    edit_page(
        page_id=page.pk,
        author=admin,
        base_revid=_base_revid(page),
        main="* Navigation\n** Start|Main Page",
    )

    groups = build_sidebar_navigation()
    assert groups is not None
    assert groups[0]["items"][0]["label"] == "Start"


def test_page_renders_parsed_navigation_with_active_state(client):
    """The shell uses the parsed tree and marks the current page."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)
    make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main=("* Explore\n" "** Home|Main Page|home\n" "** Recent|Special:RecentChanges|clock"),
        author=admin,
    )

    response = client.get("/wiki/Main%20Page")
    content = response.content.decode()

    assert response.status_code == 200
    assert '<p class="site-nav__heading">Explore</p>' in content
    assert "<span>Home</span>" in content
    assert 'href="#i-home"' in content
    assert 'aria-current="page"' in content
    # Both the desktop sidebar and the responsive drawer use the same tree.
    assert content.count('class="site-nav"') == 2
    assert "site-sidebar" in content
    assert "nav-drawer__panel" in content


def test_page_falls_back_to_static_navigation(client):
    """No sidebar page keeps the built-in Explore/Tools groups."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)

    response = client.get("/wiki/Main%20Page")
    content = response.content.decode()

    assert response.status_code == 200
    assert '<p class="site-nav__heading">Explore</p>' in content
    assert '<p class="site-nav__heading">Tools</p>' in content


def test_rendered_labels_targets_and_urls_are_escaped(client):
    """Labels, headings and URLs are escaped by the template, never trusted HTML."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)
    make_page(
        title="Sidebar",
        namespace=MEDIAWIKI,
        main=(
            "* <b>Group</b>\n"
            "** <script>alert(1)</script>|Main Page\n"
            "** External|https://example.com/?a=1&b=2"
        ),
        author=admin,
    )

    response = client.get("/wiki/Main%20Page")
    content = response.content.decode()

    assert "&lt;b&gt;Group&lt;/b&gt;" in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(1)</script>" not in content
    assert "https://example.com/?a=1&amp;b=2" in content


def test_edit_sidebar_link_requires_the_interface_right(client):
    """Only interface administrators see the edit link and reach the editor."""
    admin = _admin()
    make_page(title="Main Page", main="Home", author=admin)

    anonymous = client.get("/wiki/Main%20Page")
    assert "/edit/Djanki:Sidebar" not in anonymous.content.decode()

    editor = _member("user", "sidebar-editor")
    client.force_login(editor)
    forbidden = client.get("/edit/Djanki:Sidebar")
    assert forbidden.status_code == 403

    interface_admin = _interface_admin("sidebar-interface-admin-two")
    client.force_login(interface_admin)
    allowed = client.get("/edit/Djanki:Sidebar")
    assert allowed.status_code == 200
    page = client.get("/wiki/Main%20Page")
    assert "/edit/Djanki:Sidebar" in page.content.decode()


def test_all_messages_documents_the_sidebar(client):
    """The message catalogue documents the syntax and links to the page."""
    interface_admin = _interface_admin("sidebar-docs-admin")
    client.force_login(interface_admin)

    response = client.get(reverse("wiki-special-all-messages"))
    content = response.content.decode()

    assert response.status_code == 200
    assert "Djanki:Sidebar" in content
    assert "** Main page|Main Page" in content
    assert "/edit/Djanki:Sidebar" in content
