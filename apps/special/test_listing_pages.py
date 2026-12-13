"""Tests for the maintenance and report listings added in ADR 0057."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from apps.core.models.page import Page
from apps.core.namespaces import CATEGORY, TEMPLATE
from apps.core.services.interwiki import add_interwiki_prefix
from apps.core.titles import normalize_title
from apps.file.models import File
from apps.property.models.category import CategoryBinding
from apps.special.services.catalog import CATALOG
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db


def _reader():
    """Return a user who may read and edit but holds no special rights."""
    reader = make_user(username="listing-reader")
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def _no_read_user():
    """Return an active account without the read permission."""
    return make_user(username="listing-no-read")


def _client(user) -> Client:
    """Return a logged-in test client for ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _body(client: Client, path: str, params: dict[str, str] | None = None) -> str:
    """Return the decoded body for one listing request."""
    return client.get(path, params or {}).content.decode()


def test_catalogue_registers_the_new_listings():
    """Every page added by ADR 0057 is registered and routed."""
    expected = {
        "prefix-index",
        "deadend-pages",
        "ancient-pages",
        "fewest-revisions",
        "without-interwiki",
        "list-admins",
        "list-bots",
        "tracking-categories",
        "unpatrolled-pages",
        "pages-with-prop",
        "uncategorized-categories",
        "uncategorized-templates",
        "uncategorized-images",
    }
    assert expected <= set(CATALOG)


def test_prefix_index_filters_by_prefix_and_namespace(user):
    """Only active titles matching the prefix inside the namespace are shown."""
    make_page(title="Alpha One", author=user)
    make_page(title="Beta Two", author=user)
    make_page(title="Alpha Template", author=user, namespace=TEMPLATE)
    client = _client(user)

    body = _body(client, "/special/prefix-index/", {"prefix": "alpha", "namespace": "0"})

    assert "Alpha One" in body
    assert "Beta Two" not in body
    assert "Alpha Template" not in body


def test_deadend_pages_lists_only_pages_without_outbound_links(user):
    """A page linking elsewhere is not a dead end; redirects are skipped."""
    make_page(title="Dead End Page", author=user)
    make_page(title="Linking Page", author=user, main="[[Dead End Page]]")
    target = make_page(title="Redirect Target", author=user)
    redirect = make_page(title="Redirect Source", author=user)
    redirect.redirect_target = target
    redirect.save(update_fields=["redirect_target"])
    client = _client(user)

    body = _body(client, "/special/deadend-pages/")

    assert "Dead End Page" in body
    assert "Linking Page" not in body
    assert "Redirect Source" not in body


def test_ancient_pages_orders_oldest_first(user):
    """Creation order is preserved in the report."""
    make_page(title="Ancient First Page", author=user)
    make_page(title="Ancient Second Page", author=user)
    client = _client(user)

    body = _body(client, "/special/ancient-pages/")

    assert body.index("Ancient First Page") < body.index("Ancient Second Page")


def test_fewest_revisions_orders_lowest_first(user):
    """The report orders pages by revision count ascending."""
    make_page(title="One Revision Page", author=user)
    many = make_page(title="Many Revisions Page", author=user)
    make_revision(many, author=user, main="Second revision")
    client = _client(user)

    body = _body(client, "/special/fewest-revisions/")

    assert body.index("One Revision Page") < body.index("Many Revisions Page")


def test_without_interwiki_excludes_registered_prefix_links(user):
    """Only links that use a registered interwiki prefix count as interwiki."""
    add_interwiki_prefix(
        prefix="w",
        url_template="https://en.wikipedia.org/wiki/$1",
        actor=user,
    )
    make_page(title="Interwiki Source", author=user, main="[[w:Main Page]]")
    make_page(title="Local Link Source", author=user, main="[[Local Target]]")
    make_page(title="No Link Source", author=user, main="plain text")
    client = _client(user)

    body = _body(client, "/special/without-interwiki/")

    assert "No Link Source" in body
    assert "Local Link Source" in body
    assert "Interwiki Source" not in body


def test_list_admins_and_bots_are_readable(user):
    """Admins and bots are visible to ordinary readers."""
    admin = make_user(username="Site Admin")
    admin.groups.add(Group.objects.get(name="sysop"))
    bot = make_user(username="Bulk Bot")
    bot.groups.add(Group.objects.get(name="bot"))
    make_user(username="Ordinary Member")
    reader = _reader()
    client = _client(reader)

    admins = _body(client, "/special/list-admins/")
    bots = _body(client, "/special/list-bots/")

    assert "Site Admin" in admins
    assert "Ordinary Member" not in admins
    assert "Bulk Bot" in bots


def test_list_admins_requires_read_permission():
    """An authenticated account without read receives 403."""
    client = _client(_no_read_user())

    assert client.get("/special/list-admins/").status_code == 403
    assert client.get("/special/list-bots/").status_code == 403


def _tracking_binding(page, title: str) -> CategoryBinding:
    """Create one server-managed tracking-category membership."""
    normalized = normalize_title(title, CATEGORY)
    return CategoryBinding.objects.create(
        page=page,
        namespace=CATEGORY,
        display_title=normalized.display,
        normalized_title=normalized.key,
        is_tracking=True,
        created_revision=page.current_revision,
    )


def test_tracking_categories_count_visible_members(user):
    """Tracking categories link to the category page and count visible members."""
    visible = make_page(title="Visible Tracking Member", author=user)
    hidden = make_page(title="Hidden Tracking Member", author=user)
    hidden.is_suppressed = True
    hidden.save(update_fields=["is_suppressed"])
    _tracking_binding(visible, "Shared Tracking")
    _tracking_binding(hidden, "Hidden Tracking")
    reader = _reader()

    body = _body(_client(reader), "/special/tracking-categories/")

    assert "Shared Tracking" in body
    assert "Hidden Tracking" not in body

    admin_body = _body(_client(user), "/special/tracking-categories/")
    assert "Shared Tracking" in admin_body
    assert "Hidden Tracking" in admin_body


def test_unpatrolled_pages_requires_patrol_and_lists_current_revisions():
    """Only unpatrolled current revisions show, and patrol permission is required."""
    reader = _reader()
    pending = make_page(title="Pending Patrol Page", author=reader)
    sysop = make_user(username="patrol-sysop")
    sysop.groups.add(Group.objects.get(name="sysop"))
    make_page(title="Already Patrolled Page", author=sysop)

    assert _client(reader).get("/special/unpatrolled-pages/").status_code == 403

    client = _client(sysop)
    body = _body(client, "/special/unpatrolled-pages/")
    assert "Pending Patrol Page" in body
    assert "Already Patrolled Page" not in body

    page = Page.objects.get(pk=pending.pk)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    assert "Pending Patrol Page" not in _body(client, "/special/unpatrolled-pages/")


def test_pages_with_prop_reads_narrow_property_projection(user):
    """defaultsort and displaytitle are read from the properties slot."""
    make_page(title="Sort Key Page", author=user, default_sort_key="Beta")
    make_page(title="Plain Sort Page", author=user)
    make_page(title="Custom Display Page", author=user, display_title="Custom Title")
    client = _client(user)

    defaultsort = _body(client, "/special/pages-with-prop/")
    displaytitle = _body(client, "/special/pages-with-prop/", {"prop": "displaytitle"})

    assert "Sort Key Page" in defaultsort
    assert "Beta" in defaultsort
    assert "Plain Sort Page" not in defaultsort
    assert "Custom Display Page" in displaytitle
    assert "Custom Title" in displaytitle


def test_uncategorized_categories_and_templates(user):
    """Category and template pages with no active parent category are listed."""
    make_page(title="Loose Category", author=user, namespace=CATEGORY)
    make_page(
        title="Child Category", author=user, namespace=CATEGORY, categories=["Parent Category"]
    )
    make_page(title="Parent Category", author=user, namespace=CATEGORY)
    make_page(title="Loose Template", author=user, namespace=TEMPLATE)
    make_page(
        title="Categorized Template",
        author=user,
        namespace=TEMPLATE,
        categories=["Parent Category"],
    )
    client = _client(user)

    categories = _body(client, "/special/uncategorized-categories/")
    templates = _body(client, "/special/uncategorized-templates/")

    assert "Loose Category" in categories
    assert "Child Category" not in categories
    assert "Loose Template" in templates
    assert "Categorized Template" not in templates


def test_uncategorized_images_uses_file_description_categories(user):
    """A file whose description page has a category is not uncategorized."""
    File.objects.create(
        title="Loose.png",
        storage_key="key-loose",
        original_name="Loose.png",
        sha1="a" * 40,
        size=10,
    )
    File.objects.create(
        title="Categorized.png",
        storage_key="key-categorized",
        original_name="Categorized.png",
        sha1="b" * 40,
        size=10,
    )
    make_page(
        title="Categorized.png",
        author=user,
        namespace=6,
        categories=["Image Category"],
    )
    client = _client(user)

    body = _body(client, "/special/uncategorized-images/")

    assert "Loose.png" in body
    assert "Categorized.png" not in body


def test_suppressed_pages_are_hidden_from_reader_listings(user):
    """Every page-based listing applies the shared visibility filter."""
    page = make_page(
        title="Suppressed Secret Page",
        author=user,
        default_sort_key="Secret",
    )
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    reader = _reader()

    for path in (
        "/special/prefix-index/",
        "/special/deadend-pages/",
        "/special/ancient-pages/",
        "/special/fewest-revisions/",
        "/special/without-interwiki/",
        "/special/pages-with-prop/",
    ):
        assert "Suppressed Secret Page" not in _body(_client(reader), path), path

    admin_body = _body(_client(user), "/special/ancient-pages/")
    assert "Suppressed Secret Page" in admin_body


def test_random_in_namespace_redirects_within_the_namespace(user):
    """The chosen page comes from the requested namespace."""
    make_page(title="Random Template", author=user, namespace=TEMPLATE)
    client = _client(user)

    response = client.get("/special/random-in-namespace/", {"namespace": str(TEMPLATE)})

    assert response.status_code == 302
    assert response["Location"].endswith("/wiki/Template:Random_Template")
    assert client.get("/special/random-in-namespace/", {"namespace": "999"}).status_code == 404


def test_random_in_category_redirects_to_a_member(user):
    """The chosen page belongs to the requested category."""
    make_page(title="Category Member Page", author=user, categories=["Random Category"])
    client = _client(user)

    response = client.get("/special/random-in-category/", {"category": "Random Category"})

    assert response.status_code == 302
    assert response["Location"].endswith("/wiki/Category_Member_Page")
    assert (
        client.get("/special/random-in-category/", {"category": "Missing Category"}).status_code
        == 404
    )


def test_random_redirect_redirects_to_a_redirect(user):
    """Only redirect pages are candidates."""
    target = make_page(title="Random Redirect Target", author=user)
    source = make_page(title="Random Redirect Source", author=user)
    source.redirect_target = target
    source.save(update_fields=["redirect_target"])
    client = _client(user)

    response = client.get("/special/random-redirect/")

    assert response.status_code == 302
    assert response["Location"].endswith("/wiki/Random_Redirect_Source")

    source.redirect_target = None
    source.save(update_fields=["redirect_target"])
    assert client.get("/special/random-redirect/").status_code == 404


def test_random_routes_require_read_permission():
    """All random tools require the base read right."""
    client = _client(_no_read_user())

    for path in (
        "/special/random-in-category/",
        "/special/random-in-namespace/",
        "/special/random-redirect/",
    ):
        assert client.get(path).status_code == 403, path


def test_special_index_links_the_random_tools(user):
    """The special index exposes the three new random pages."""
    body = _body(_client(user), "/special/")

    assert "/special/random-in-category/" in body
    assert "/special/random-in-namespace/" in body
    assert "/special/random-redirect/" in body
