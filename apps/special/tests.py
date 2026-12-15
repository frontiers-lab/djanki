"""Tests for unified operation history."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.core.paginator import Paginator
from django.test import Client
from django.utils import timezone
from django.utils.translation import gettext, override

from apps.core.services.content import default_properties
from apps.core.services.pages import create_page, delete_page, edit_page
from apps.special.models import OperationLog
from apps.special.services.cells import page_cell, text_cell, title_cell
from apps.special.services.listings import (
    Column,
    Listing,
    Param,
    get_listing,
    listing_sections,
    resolve_params,
)
from apps.user.services.blocks import block_user
from apps.user.services.watchlist import watch_page
from apps.user.models import Watch
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db


def test_page_mutations_are_recorded_and_queryable(api_client, user):
    """Page operation events are persisted and filtered through the read API."""
    page = create_page(
        title="Logged page",
        main_content="Initial text",
        author=user,
        comment="Create for audit",
    ).value

    entry = OperationLog.objects.get(event="page.created", target_id=page.pk)
    assert entry.actor_id == user.pk
    assert entry.target_title == "Logged page"
    assert entry.reason == "Create for audit"

    response = api_client.get(
        "/api/v1/operations/",
        {"target_type": "page", "target_id": page.pk},
    )

    assert response.status_code == 200
    assert response.data["results"][0]["event"] == "page.created"


def test_operation_filter_rejects_reversed_time_range(api_client):
    """A since filter later than until returns a client validation error."""
    response = api_client.get(
        "/api/v1/operations/",
        {"since": "2025-01-02T00:00:00Z", "until": "2025-01-01T00:00:00Z"},
    )

    assert response.status_code == 400


def test_simplified_chinese_catalog_translates_operation_labels():
    """The shipped Chinese catalog translates operation-history model labels."""
    with override("zh-hans"):
        assert gettext("Operation log") == "操作日志"


def _sample_listing() -> Listing:
    """Return a listing used only by the framework tests."""
    return Listing(
        slug="sample",
        title="Sample",
        description="Sample listing",
        section="pages",
        columns=(Column("title", "Title", "text"),),
        source=lambda request, params: [],
        row=lambda obj, user: [text_cell(str(obj))],
        params=(Param("prefix", "Prefix"),),
    )


def test_listing_registry_lookup_and_sections():
    """Lookups take an explicit registry, and sections keep their order."""
    listing = _sample_listing()
    registry = {"sample": listing}
    assert get_listing("sample", registry) is listing
    assert get_listing("missing", registry) is None
    assert [section for section, _ in listing_sections(registry)] == ["pages"]


def test_resolve_params_ignores_unknown_and_truncates():
    """Unknown params are dropped and long values are truncated."""
    listing = _sample_listing()
    params = resolve_params(listing, {"prefix": "A" * 500, "unknown": "x"})
    assert params["prefix"] == "A" * 255


def test_cells_render_page_and_title_links(user):
    """Page and title cells point at canonical wiki URLs."""
    page = make_page(title="Cell Page", author=user)
    cell = page_cell(page)
    assert cell["url"] == "/wiki/Cell_Page"
    assert title_cell(14, "Cat")["url"] == "/wiki/Category:Cat"


def _base(page) -> int:
    """Return the page's current revision id, asserting it exists."""
    assert page.current_revision_id is not None
    return page.current_revision_id


def _reader():
    """Create a user who may read but holds no administrative rights."""
    reader = make_user(username="reader")
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def test_blocks_list_requires_block_permission():
    """Block data is limited to callers who may block."""
    reader = _reader()
    client = Client()
    client.force_login(reader)

    assert client.get("/special/blocks/").status_code == 403
    assert client.get("/special/new-pages/").status_code == 200


def test_suppressed_pages_are_hidden_from_readers(user):
    """A suppressed page does not leak through a listing."""
    page = make_page(title="Suppressed Listing Page", author=user)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    reader = _reader()
    client = Client()
    client.force_login(reader)

    body = client.get("/special/new-pages/").content.decode()

    assert "Suppressed Listing Page" not in body


def test_suppressed_pages_are_hidden_from_delete_only_holders(user):
    """Holding delete_page is not enough to see page-level suppression."""
    page = make_page(title="Oversighted Listing Page", author=user)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    sysop = make_user(username="delete-only")
    sysop.groups.add(Group.objects.get(name="sysop"))
    client = Client()
    client.force_login(sysop)

    body = client.get("/special/new-pages/").content.decode()

    assert "Oversighted Listing Page" not in body
    # The superuser/oversight path still sees it.
    admin_client = Client()
    admin_client.force_login(user)
    assert "Oversighted Listing Page" in admin_client.get("/special/new-pages/").content.decode()


def _redirect(page, target, user):
    """Turn ``page`` into a redirect to ``target``."""
    properties = default_properties(page.primary_title or "")
    properties["redirect"] = {"target_page_id": target.pk}
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=_base(page),
        properties=properties,
    )
    page.refresh_from_db()


def test_broken_redirects_lists_only_broken_targets(user):
    """Redirects to deleted targets are listed; live targets are not."""
    target = make_page(title="Broken Target", author=user)
    other = make_page(title="Live Target", author=user)
    good = make_page(title="Good Redirect", author=user)
    _redirect(good, other, user)
    bad = make_page(title="Bad Redirect", author=user)
    _redirect(bad, target, user)
    delete_page(page_id=target.pk, author=user, base_revid=_base(target))

    client = Client()
    client.force_login(user)
    body = client.get("/special/broken-redirects/").content.decode()

    assert "Bad Redirect" in body
    assert "Good Redirect" not in body


def test_lonely_pages_excludes_linked_targets(user):
    """A page with an inbound link is not lonely."""
    make_page(title="Linked Page", author=user)
    make_page(title="Lonely Page", author=user)
    make_page(title="Linking Page", main="[[Linked Page]]", author=user)

    client = Client()
    client.force_login(user)
    body = client.get("/special/lonely-pages/").content.decode()

    assert "Lonely Page" in body
    assert "Linked Page" not in body


def test_blocks_list_shows_active_only(user):
    """Active blocks are listed with their target name."""
    blocked = make_user(username="banned-user")
    block_user(target=blocked, blocked_by=user)

    client = Client()
    client.force_login(user)
    body = client.get("/special/blocks/").content.decode()

    assert "banned-user" in body


def test_action_requires_maintenance_permission(plain_user):
    """Only callers with core.run_maintenance may run maintenance."""
    client = Client()
    client.force_login(plain_user)

    assert client.post("/special/maintenance/rebuild-link-bindings/").status_code == 403


def test_action_rejects_get(user):
    """Maintenance actions are POST-only."""
    client = Client()
    client.force_login(user)

    assert client.get("/special/maintenance/rebuild-link-bindings/").status_code == 405


def test_action_runs_and_audits_once(user):
    """A run executes the service and records one audit row."""
    client = Client()
    client.force_login(user)

    response = client.post("/special/maintenance/rebuild-link-bindings/", {"mode": "run"})

    assert response.status_code == 200
    assert OperationLog.objects.filter(event="maintenance.link_bindings").count() == 1


def test_interface_message_rebuild_is_registered(user):
    """The interface projection is reachable from the maintenance UI."""
    client = Client()
    client.force_login(user)

    response = client.post("/special/maintenance/rebuild-interface-messages/", {"mode": "run"})

    assert response.status_code == 200
    assert OperationLog.objects.filter(event="maintenance.interface_messages").count() == 1


def test_gc_run_requires_confirmation(user):
    """GC refuses to run without an explicit confirmation."""
    client = Client()
    client.force_login(user)

    response = client.post("/special/maintenance/gc-content/", {"mode": "run"})

    assert response.status_code == 400
    assert "confirm" in response.content.decode()


def test_all_pages_filters_prefix(user):
    """The all-pages listing filters by normalized prefix."""
    make_page(title="Alpha Page", author=user)
    make_page(title="Beta Page", author=user)
    client = Client()
    client.force_login(user)

    body = client.get("/special/all-pages/", {"prefix": "Al"}).content.decode()

    assert "Alpha Page" in body
    assert "Beta Page" not in body


def test_double_redirects_lists_only_chains(user):
    """Only redirects whose target is itself a redirect are listed."""
    target = make_page(title="Chain Target", author=user)
    middle = make_page(title="Chain Middle", author=user)
    first = make_page(title="Chain First", author=user)
    _redirect(middle, target, user)
    _redirect(first, middle, user)
    client = Client()
    client.force_login(user)

    body = client.get("/special/double-redirects/").content.decode()

    assert "Chain First" in body
    assert body.count("Chain Middle") == 1


def test_protected_pages_show_active_level(user):
    """Active protection is listed with its level."""
    from apps.core.services.protection import protect_page

    page = make_page(title="Guarded Page", author=user)
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=_base(page),
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/protected-pages/").content.decode()

    assert "Guarded Page" in body
    assert "sysop" in body


def test_short_pages_order_by_size(user):
    """Short pages put the smaller main slot first."""
    make_page(title="Tiny Page", author=user, main="a")
    make_page(title="Large Page", author=user, main="x" * 500)
    client = Client()
    client.force_login(user)

    body = client.get("/special/short-pages/").content.decode()

    assert body.index("Tiny Page") < body.index("Large Page")


def test_uncategorized_pages_excludes_categorized(user):
    """Pages with an active category are not listed."""
    make_page(title="Categorized Page", author=user, categories=["Some Category"])
    make_page(title="Uncategorized Page", author=user)
    client = Client()
    client.force_login(user)

    body = client.get("/special/uncategorized-pages/").content.decode()

    assert "Uncategorized Page" in body
    assert "Categorized Page" not in body


def test_page_info_shows_protection_and_categories(user):
    """Page info summarizes protection and category membership."""
    from apps.core.services.protection import protect_page

    page = make_page(title="Info Page", author=user, categories=["Info Category"])
    protect_page(
        page_id=page.pk,
        author=user,
        protection={"edit": "sysop"},
        base_revid=_base(page),
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/page-info/", {"title": "Info Page"}).content.decode()

    assert "Info Page" in body
    assert "sysop" in body
    assert "Info Category" in body


def test_page_info_shows_watcher_count_only(user, plain_user):
    """Page info counts unexpired watchers and is gated by the read right."""
    page = make_page(title="Watched Info Page", author=user)
    other = make_page(title="Unwatched Info Page", author=user)
    # Creating a page auto-watches it for a user whose preference allows it.
    Watch.objects.filter(user=user).delete()
    watch_page(user=user, page=page)
    watch_page(user=plain_user, page=page)
    client = Client()
    client.force_login(user)

    watched = client.get("/special/page-info/", {"title": "Watched Info Page"})
    unwatched = client.get("/special/page-info/", {"title": "Unwatched Info Page"})

    assert watched.status_code == 200
    assert watched.context["watchers"] == 2
    assert unwatched.context["watchers"] == 0
    assert other.pk != page.pk

    reader_without_right = Client()
    reader_without_right.force_login(plain_user)
    denied = reader_without_right.get("/special/page-info/", {"title": "Watched Info Page"})
    assert denied.status_code == 403


def test_category_tree_nests_child_under_parent(user):
    """A category page appears under the category it belongs to."""
    make_page(title="Parent Category", author=user, namespace=14)
    make_page(
        title="Child Category",
        author=user,
        namespace=14,
        categories=["Parent Category"],
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/category-tree/").content.decode()

    assert "Parent Category" in body
    assert "Child Category" in body
    assert body.index("Parent Category") < body.index("Child Category")


def _make_file(title: str, sha1: str = "a" * 40, mime_type: str = "image/png"):
    """Create one file row for report tests."""
    from apps.file.models import File

    return File.objects.create(
        title=title,
        storage_key=f"key-{title}",
        original_name=title,
        sha1=sha1,
        mime_type=mime_type,
        size=10,
    )


def test_unused_files_excludes_used_file(user):
    """Only files without an active use are listed."""
    _make_file("Used.png")
    _make_file("Unused.png", sha1="b" * 40)
    make_page(title="Uses File", author=user, main="[[File:Used.png]]")
    client = Client()
    client.force_login(user)

    body = client.get("/special/unused-files/").content.decode()

    assert "Unused.png" in body
    assert "Used.png" not in body


def test_duplicate_files_groups_equal_sha1(user):
    """Files sharing a SHA-1 are listed together."""
    _make_file("A.png")
    _make_file("B.png")
    client = Client()
    client.force_login(user)

    body = client.get("/special/duplicate-files/").content.decode()

    assert "A.png" in body
    assert "B.png" in body


@pytest.mark.parametrize("group_count", [3, 12])
def test_duplicate_file_queries_are_bounded(group_count, rf, django_assert_num_queries):
    """Count, page selection and title lookup stay constant as more groups are added."""
    for index in range(group_count):
        for prefix in ("B", "A"):
            _make_file(f"{prefix}{index}.png", sha1=f"{index:040x}")
    removed = _make_file("Removed.png", sha1="0" * 40)
    removed.is_deleted = True
    removed.save(update_fields=["is_deleted"])

    request = rf.get("/special/duplicate-files/")
    listing = get_listing("duplicate-files")
    assert listing is not None and listing.decorate is not None
    with django_assert_num_queries(3):
        page = Paginator(listing.source(request, {}), 2).page(1)
        groups = list(page)
        listing.decorate(request, groups)
        assert page.paginator.count == group_count
        assert [group["titles"] for group in groups] == [["A0.png", "B0.png"], ["A1.png", "B1.png"]]


def test_media_statistics_aggregates_mime_types(user):
    """Counts and bytes are grouped by MIME type."""
    _make_file("One.png")
    _make_file("Two.png", sha1="b" * 40)
    client = Client()
    client.force_login(user)

    body = client.get("/special/media-statistics/").content.decode()

    assert "image/png" in body
    assert ">2<" in body


def test_unused_templates_excludes_transcluded(user):
    """A template referenced by a page is not unused."""
    make_page(title="Unused Template", author=user, namespace=10)
    make_page(title="Used Template", author=user, namespace=10)
    make_page(title="Transcluder", author=user, main="{{Used Template}}")
    client = Client()
    client.force_login(user)

    body = client.get("/special/unused-templates/").content.decode()

    assert "Unused Template" in body
    assert "Used Template" not in body


def test_unused_categories_excludes_members(user):
    """A category with an active member is not unused."""
    make_page(title="Empty Category", author=user, namespace=14)
    make_page(title="Full Category", author=user, namespace=14)
    make_page(title="Member Page", author=user, categories=["Full Category"])
    client = Client()
    client.force_login(user)

    body = client.get("/special/unused-categories/").content.decode()

    assert "Empty Category" in body
    assert "Full Category" not in body


def test_active_users_lists_recent_editors():
    """A recent editor appears in the active-users report."""
    reader = _reader()
    make_page(title="Edited Page", author=reader)
    client = Client()
    client.force_login(reader)

    body = client.get("/special/active-users/").content.decode()

    assert "reader" in body


def test_user_contributions_filters_by_user():
    """Contributions show only the requested user's revisions."""
    reader = _reader()
    make_page(title="Contribution Page", author=reader)
    make_page(title="Other Page", author=make_user(username="other-author", superuser=True))
    client = Client()
    client.force_login(reader)

    body = client.get("/special/user-contributions/", {"user": "reader"}).content.decode()

    assert "Contribution Page" in body
    assert "Other Page" not in body


def test_groups_list_shows_permission_counts(user):
    """Groups are listed with their permission counts."""
    client = Client()
    client.force_login(user)

    body = client.get("/special/groups/").content.decode()

    assert "sysop" in body
    assert "Permissions" in body


def test_system_pages_render(user):
    """Statistics, version and namespace pages render."""
    client = Client()
    client.force_login(user)

    for path in (
        "/special/statistics/",
        "/special/version/",
        "/special/namespaces/",
    ):
        assert client.get(path).status_code == 200


def test_random_redirects_to_a_page(user):
    """The random page route redirects to a visible page."""
    make_page(title="Random Target", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/special/random/")

    assert response.status_code == 302
    assert "/wiki/" in response["Location"]


def test_wanted_pages_counts_and_resolves(user):
    """Unresolved link targets are counted until the page exists."""
    make_page(title="Wanted Source A", author=user, main="[[Missing Wanted Page]]")
    make_page(title="Wanted Source B", author=user, main="[[Missing Wanted Page]]")
    client = Client()
    client.force_login(user)

    body = client.get("/special/wanted-pages/").content.decode()
    assert "Missing Wanted Page" in body
    assert ">2<" in body

    make_page(title="Missing Wanted Page", author=user)
    body = client.get("/special/wanted-pages/").content.decode()
    assert "Missing Wanted Page" not in body


def test_wanted_categories_files_and_templates(user):
    """Unresolved category, file and template references are reported."""
    make_page(title="Declares Category", author=user, categories=["Wanted Category"])
    make_page(title="Uses File", author=user, main="[[File:Wanted File.png]]")
    make_page(title="Uses Template", author=user, main="{{Wanted Template}}")
    client = Client()
    client.force_login(user)

    assert "Wanted Category" in client.get("/special/wanted-categories/").content.decode()
    assert "Wanted File.png" in client.get("/special/wanted-files/").content.decode()
    assert "Wanted Template" in client.get("/special/wanted-templates/").content.decode()


def test_what_links_here_lists_sources(user):
    """The report lists pages linking to the requested title."""
    make_page(title="Link Target Page", author=user)
    make_page(title="Link Source Page", author=user, main="[[Link Target Page]]")
    client = Client()
    client.force_login(user)

    body = client.get("/special/what-links-here/", {"title": "Link Target Page"}).content.decode()

    assert "Link Source Page" in body


def test_most_linked_pages_orders_by_inbound_count(user):
    """Resolved targets are ordered by the number of inbound links."""
    make_page(title="Popular Target", author=user)
    make_page(title="Popular Source A", author=user, main="[[Popular Target]]")
    make_page(title="Popular Source B", author=user, main="[[Popular Target]]")
    client = Client()
    client.force_login(user)

    body = client.get("/special/most-linked-pages/").content.decode()

    assert "Popular Target" in body
    assert ">2<" in body


def test_related_changes_lists_linked_revisions(user):
    """Changes to pages linked from the hub are listed."""
    make_page(title="Linked Change Target", author=user)
    make_page(title="Related Hub", author=user, main="[[Linked Change Target]]")
    client = Client()
    client.force_login(user)

    body = client.get("/special/related-changes/", {"title": "Related Hub"}).content.decode()

    assert "Linked Change Target" in body


def test_related_changes_uses_query_count_independent_of_links(user, django_assert_num_queries):
    """Link matching stays in the database even for a hub with more than 200 links."""
    from apps.special.services.catalog.links import _related_changes

    target = make_page(title="Related target", author=user)
    make_page(
        title="Large hub",
        author=user,
        main="[[Related target]] " + " ".join(f"[[No page {i}]]" for i in range(201)),
    )
    request = type("Request", (), {"user": user})()
    # Cache the permission lookups; render only revision IDs, with no template prefetch.
    baseline = _related_changes(request, {"title": "Large hub"})
    assert list(baseline.values_list("page_id", flat=True)) == [target.pk]
    with django_assert_num_queries(0):
        assert "EXISTS" in str(baseline.query)
    assert len(baseline.query.sql_with_params()[1]) < 20


def test_external_link_search_finds_urls(user):
    """External-link search matches the URL and shows the source page."""
    make_page(
        title="External Source",
        author=user,
        main="[site](https://example.org/page)",
        content_model="markdown",
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/external-link-search/", {"q": "example.org"}).content.decode()

    assert "https://example.org/page" in body
    assert "External Source" in body


def test_lonely_talk_pages_are_listed(user):
    """An unlinked talk page appears in the talk-page report."""
    make_page(title="Lonely Topic", author=user, namespace=1)
    client = Client()
    client.force_login(user)

    body = client.get("/special/lonely-talk-pages/").content.decode()

    assert "Lonely Topic" in body


def test_user_contributions_hides_suppressed_and_deleted(user):
    """Suppressed revisions and deleted pages do not leak through contributions."""
    from apps.core.services.pages import delete_page, suppress_revision

    reader = _reader()
    page = create_page(
        title="Contribution Hiding",
        main_content="old",
        author=reader,
        comment="secret comment",
    ).value
    make_revision(page, main="new", author=reader, comment="visible comment")
    first = page.revisions.get(page_rev_number=1)
    suppress_revision(revision_id=first.pk, author=user)
    deleted = make_page(title="Deleted Contribution Page", author=reader)
    delete_page(page_id=deleted.pk, author=user, base_revid=_base(deleted))

    client = Client()
    client.force_login(reader)
    body = client.get("/special/user-contributions/", {"user": "reader"}).content.decode()

    assert "secret comment" not in body
    assert "visible comment" in body
    assert "Deleted Contribution Page" not in body


def test_log_hides_delete_events_from_readers(user):
    """Delete/restore log rows require the deleted-content right."""
    page = make_page(title="Deleted Log Page", author=user)
    delete_page(page_id=page.pk, author=user, base_revid=_base(page))
    reader = _reader()

    reader_client = Client()
    reader_client.force_login(reader)
    reader_log = reader_client.get("/special/log/", {"event": "page.deleted"}).content.decode()
    assert "Deleted Log Page" not in reader_log
    api = reader_client.get("/api/v1/operations/", {"event": "page.deleted"})
    assert api.json()["results"] == []

    admin_client = Client()
    admin_client.force_login(user)
    admin_log = admin_client.get("/special/log/", {"event": "page.deleted"}).content.decode()
    assert "Deleted Log Page" in admin_log


def test_redirects_hide_suppressed_targets(user):
    """A redirect to a suppressed page is not shown to readers."""
    target = make_page(title="Suppressed Redirect Target", author=user)
    target.is_suppressed = True
    target.save(update_fields=["is_suppressed"])
    source = make_page(title="Redirect Source", author=user)
    _redirect(source, target, user)
    reader = _reader()

    client = Client()
    client.force_login(reader)
    body = client.get("/special/redirects/").content.decode()

    assert "Suppressed Redirect Target" not in body


def test_related_changes_rejects_suppressed_hub(user):
    """A suppressed hub does not expose its outgoing link graph."""
    make_page(title="Hidden Related Target", author=user)
    hub = make_page(title="Suppressed Hub", author=user, main="[[Hidden Related Target]]")
    hub.is_suppressed = True
    hub.save(update_fields=["is_suppressed"])
    reader = _reader()

    client = Client()
    client.force_login(reader)
    body = client.get("/special/related-changes/", {"title": "Suppressed Hub"}).content.decode()

    assert "Hidden Related Target" not in body


def test_delete_removes_template_bindings(user):
    """Deleting a source page releases its template bindings."""
    from apps.template.models import TemplateBinding

    template = make_page(title="Delete Cleanup Template", author=user, namespace=10)
    source = make_page(
        title="Delete Cleanup Source",
        author=user,
        main="{{Delete Cleanup Template}}",
    )
    assert TemplateBinding.objects.filter(source_page=source, template_page=template).exists()
    delete_page(page_id=source.pk, author=user, base_revid=_base(source))
    assert not TemplateBinding.objects.filter(source_page=source).exists()


def test_unused_templates_ignore_deleted_transcluders(user):
    """A template used only by a deleted page is unused again."""
    make_page(title="Deleted Transclusion Template", author=user, namespace=10)
    source = make_page(
        title="Transcluder To Delete",
        author=user,
        main="{{Deleted Transclusion Template}}",
    )
    delete_page(page_id=source.pk, author=user, base_revid=_base(source))
    reader = _reader()
    client = Client()
    client.force_login(reader)

    body = client.get("/special/unused-templates/").content.decode()

    assert "Deleted Transclusion Template" in body


def test_unused_files_ignore_suppressed_sources(user):
    """A file used only by a suppressed page is unused for readers."""
    _make_file("Suppressed Use.png")
    source = make_page(
        title="Suppressed File User",
        author=user,
        main="[[File:Suppressed Use.png]]",
    )
    source.is_suppressed = True
    source.save(update_fields=["is_suppressed"])
    reader = _reader()
    client = Client()
    client.force_login(reader)

    body = client.get("/special/unused-files/").content.decode()

    assert "Suppressed Use.png" in body


def test_category_tree_handles_cycles(user):
    """Mutually nested categories still render instead of disappearing."""
    make_page(title="Cycle A", author=user, namespace=14, categories=["Cycle B"])
    make_page(title="Cycle B", author=user, namespace=14, categories=["Cycle A"])
    client = Client()
    client.force_login(user)

    body = client.get("/special/category-tree/").content.decode()

    assert "Cycle A" in body
    assert "Cycle B" in body


def test_redirect_listing_hides_a_suppressed_source_page(user):
    """Redirect listings apply visibility to the page they display, not its target."""
    target = make_page(title="Visible Target", author=user)
    source = make_page(title="Hidden Redirect", author=user)
    _redirect(source, target, user)
    source.is_suppressed = True
    source.save(update_fields=["is_suppressed"])

    reader = make_user(username="redirect-reader")
    reader.groups.add(Group.objects.get(name="user"))
    client = Client()
    client.force_login(reader)

    body = client.get("/special/redirects/").content.decode()

    assert "Hidden Redirect" not in body


def test_uncategorized_files_lists_uncategorized_and_legacy(user, settings, tmp_path):
    """Files without categories, including legacy files, are listed."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.models import File
    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Categorized.txt", b"x"),
        author=user,
        categories=["Manuals"],
    )
    upload_file(uploaded_file=SimpleUploadedFile("Plain.txt", b"x"), author=user)
    File.objects.create(
        title="Legacy.txt",
        namespace=6,
        storage_key="uploads/legacy-special",
        original_name="Legacy.txt",
        mime_type="text/plain",
        size=1,
        sha1="0" * 40,
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/uncategorized-files/").content.decode()

    assert "Plain.txt" in body
    assert "Legacy.txt" in body
    assert "Categorized.txt" not in body


def _protect(
    page,
    *,
    author,
    action: str = "edit",
    level: str = "sysop",
    expires_at=None,
    reason: str = "",
):
    """Apply one protection through the core service."""
    from apps.core.services.protection import protect_page

    return protect_page(
        page_id=page.pk,
        author=author,
        protection={action: level},
        base_revid=_base(page),
        expires_at=expires_at,
        reason=reason,
    )


def test_protection_log_lists_changes_and_filters(user):
    """Protection changes render with page, level change, performer and reason."""
    page = make_page(title="Guarded Log Page", author=user)
    _protect(
        page,
        author=user,
        reason="vandalism",
        expires_at=timezone.now() + timedelta(days=30),
    )
    client = Client()
    client.force_login(user)

    assert "Protection log" in client.get("/special/").content.decode()
    body = client.get("/special/protection-log/").content.decode()
    assert "Guarded Log Page" in body
    assert "open → sysop" in body
    assert "vandalism" in body
    assert "alice" in body

    def listing_body(**params) -> str:
        return client.get("/special/protection-log/", params).content.decode()

    assert "Guarded Log Page" in listing_body(page="Guarded")
    assert "Guarded Log Page" not in listing_body(page="Other")
    assert "Guarded Log Page" in listing_body(action="edit")
    assert "Guarded Log Page" not in listing_body(action="move")
    assert "Guarded Log Page" in listing_body(level="sysop")
    assert "Guarded Log Page" not in listing_body(level="autoconfirmed")
    assert "Guarded Log Page" in listing_body(performer="alice")
    assert "Guarded Log Page" not in listing_body(performer="nobody")


def test_protection_log_hides_suppressed_pages_and_deleted_pages_from_readers(user):
    """Readers never see suppressed or deleted pages; delete-capable admins audit both."""
    from apps.core.services.pages import delete_page

    page = make_page(title="Hidden Log Page", author=user)
    _protect(page, author=user, reason="suppressed audit")
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    assert "Hidden Log Page" not in reader_client.get("/special/protection-log/").content.decode()

    admin_client = Client()
    admin_client.force_login(user)
    assert "Hidden Log Page" in admin_client.get("/special/protection-log/").content.decode()

    delete_page(page_id=page.pk, author=user, base_revid=_base(page))
    reader_body = reader_client.get("/special/protection-log/").content.decode()
    assert "Hidden Log Page" not in reader_body
    assert "suppressed audit" not in reader_body
    assert "suppressed audit" in admin_client.get("/special/protection-log/").content.decode()


def test_deleted_page_protection_log_is_visible_to_delete_capable_admins(user):
    """A sysop holding ``core.delete_page`` can audit a deleted page's protection log."""
    from django.contrib.auth.models import Group

    from apps.core.services.pages import delete_page
    from tests.factories import make_user

    page = make_page(title="Deleted Audit Page", author=user)
    _protect(page, author=user, reason="deleted audit reason")
    delete_page(page_id=page.pk, author=user, base_revid=_base(page))

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    assert (
        "deleted audit reason" not in reader_client.get("/special/protection-log/").content.decode()
    )

    sysop = make_user(username="auditing-sysop")
    sysop.groups.add(Group.objects.get(name="sysop"))
    sysop_client = Client()
    sysop_client.force_login(sysop)
    assert "deleted audit reason" in sysop_client.get("/special/protection-log/").content.decode()


def test_protection_log_expiry_state_filters(user):
    """Expiry filters separate indefinite, expired, active and soon rows."""
    now = timezone.now()
    indefinite = make_page(title="Indefinite Protection", author=user)
    _protect(indefinite, author=user, expires_at=None)
    active = make_page(title="Active Protection", author=user)
    _protect(active, author=user, expires_at=now + timedelta(days=30))
    soon = make_page(title="Soon Protection", author=user)
    _protect(soon, author=user, expires_at=now + timedelta(days=2))
    expired = make_page(title="Expired Protection", author=user)
    _protect(expired, author=user, expires_at=now + timedelta(days=1))
    expired.protection_logs.update(expires_at=now - timedelta(days=1))

    client = Client()
    client.force_login(user)

    def listing_body(expiry: str) -> str:
        return client.get("/special/protection-log/", {"expiry": expiry}).content.decode()

    indefinite_body = listing_body("indefinite")
    assert "Indefinite Protection" in indefinite_body
    assert "Active Protection" not in indefinite_body
    assert "Soon Protection" not in indefinite_body
    assert "Expired Protection" not in indefinite_body

    expired_body = listing_body("expired")
    assert "Expired Protection" in expired_body
    assert "Active Protection" not in expired_body
    assert "Soon Protection" not in expired_body
    assert "Indefinite Protection" not in expired_body

    active_body = listing_body("active")
    assert "Active Protection" in active_body
    assert "Soon Protection" in active_body
    assert "Expired Protection" not in active_body
    assert "Indefinite Protection" not in active_body

    soon_body = listing_body("soon")
    assert "Soon Protection" in soon_body
    assert "Active Protection" not in soon_body
    assert "Expired Protection" not in soon_body
    assert "Indefinite Protection" not in soon_body


def test_category_page_lists_file_pages(user, settings, tmp_path):
    """A categorized file description page appears as a category member."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Manuals File.txt", b"x"),
        author=user,
        categories=["Manuals"],
    )
    client = Client()
    client.force_login(user)

    body = client.get("/wiki/Category:Manuals").content.decode()

    assert "Manuals File.txt" in body


def test_dedicated_delete_log_visibility_and_unknown_type(user):
    """Delete rows stay hidden from readers, and unknown log types are 404."""
    from apps.core.models.page import Page

    page = make_page(title="Dedicated Delete Page", author=user)
    delete_page(page_id=page.pk, author=user, base_revid=_base(page), reason="cleanup")

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    admin_client = Client()
    admin_client.force_login(user)

    assert reader_client.get("/special/log/delete/").status_code == 200
    reader_body = reader_client.get("/special/log/delete/").content.decode()
    assert "Dedicated Delete Page" not in reader_body

    admin_body = admin_client.get("/special/log/delete/").content.decode()
    assert "Dedicated Delete Page" in admin_body
    assert "cleanup" in admin_body
    assert "delete" in admin_body

    assert Page.objects.filter(pk=page.pk, is_deleted=True).exists()
    assert reader_client.get("/special/log/nonsense/").status_code == 404
    assert admin_client.get("/special/log/nonsense/").status_code == 404


def test_dedicated_move_log_links_filters_and_tabs(user):
    """Move rows link the page target and honour target/performer/day filters."""
    from apps.core.services.moves import move_page

    page = make_page(title="Move Origin", author=user)
    move_page(
        page_id=page.pk,
        new_title="Move Destination",
        author=user,
        base_revid=_base(page),
        reason="rename reason",
        create_redirect=False,
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/log/move/").content.decode()
    assert "Move Destination" in body
    assert "Move Origin → Move Destination" in body
    assert 'href="/wiki/Move_Destination"' in body
    assert "rename reason" in body
    assert 'href="/special/log/delete/"' in body
    assert 'href="/special/log/"' in body

    def listing_body(**params) -> str:
        return client.get("/special/log/move/", params).content.decode()

    assert "Move Destination" in listing_body(target="Dest")
    assert "Move Destination" not in listing_body(target="Other")
    assert "Move Destination" in listing_body(performer="alice")
    assert "Move Destination" not in listing_body(performer="nobody")
    assert "Move Destination" in listing_body(days="1")

    OperationLog.objects.filter(event="page.moved").update(
        created_at=timezone.now() - timedelta(days=10)
    )
    assert "Move Destination" not in listing_body(days="1")


def test_dedicated_block_log_requires_block_right(user):
    """Block history is only shown to callers holding the block right."""
    blocked = make_user(username="blocked-log-user")
    block_user(
        target=blocked,
        blocked_by=user,
        reason="spam",
        expires_at=timezone.now() + timedelta(days=7),
    )

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    assert reader_client.get("/special/log/block/").status_code == 403

    admin_client = Client()
    admin_client.force_login(user)
    body = admin_client.get("/special/log/block/").content.decode()
    assert "blocked-log-user" in body
    assert "spam" in body
    assert "expires" in body
    assert "blocked-log-user" not in (
        admin_client.get("/special/log/block/", {"performer": "nobody"}).content.decode()
    )


def test_dedicated_rights_log_lists_changes(user):
    """Rights rows show the target, group delta and reason."""
    from apps.user.services.rights import change_user_groups

    target = make_user(username="rights-target")
    target.groups.add(Group.objects.get(name="user"))
    change_user_groups(target=target, actor=user, add={"sysop"}, reason="promotion")

    reader = _reader()
    reader_client = Client()
    reader_client.force_login(reader)
    reader_body = reader_client.get("/special/log/rights/").content.decode()
    assert "rights-target" in reader_body
    assert "+ sysop" in reader_body

    admin_client = Client()
    admin_client.force_login(user)
    body = admin_client.get("/special/log/rights/").content.decode()
    assert "rights-target" in body
    assert "+ sysop" in body
    assert "promotion" in body
    assert 'href="/contributions/rights-target"' in body


def test_dedicated_upload_log_lists_size_and_link(user, settings, tmp_path):
    """Upload rows link the file target and show its size."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Log Upload.txt", b"abc"),
        author=user,
        comment="uploaded",
    )
    client = Client()
    client.force_login(user)

    body = client.get("/special/log/upload/").content.decode()

    assert "Log Upload.txt" in body
    assert "3 bytes" in body
    assert "uploaded" in body
    assert 'href="/wiki/File:Log_Upload.txt"' in body


def test_dedicated_patrol_log_hides_suppressed_revisions(user):
    """Suppressed revision patrol rows stay hidden from callers without review rights."""
    from apps.core.services.pages import suppress_revision
    from apps.core.services.patrol import patrol_revision

    reader = _reader()
    page = make_page(title="Patrol Log Page", author=user)
    revision = make_revision(page, main="second version", author=reader)
    patrol_revision(revision_id=revision.pk, actor=user)

    reader_client = Client()
    reader_client.force_login(reader)
    admin_client = Client()
    admin_client.force_login(user)

    assert "Patrol Log Page" in admin_client.get("/special/log/patrol/").content.decode()
    assert "Patrol Log Page" in reader_client.get("/special/log/patrol/").content.decode()

    suppress_revision(revision_id=revision.pk, author=user)

    assert "Patrol Log Page" not in reader_client.get("/special/log/patrol/").content.decode()
    assert "Patrol Log Page" in admin_client.get("/special/log/patrol/").content.decode()


def test_dedicated_log_paginates_fifty_per_page(user):
    """Dedicated logs paginate at fifty rows."""
    for index in range(55):
        OperationLog.objects.create(
            event="page.patrolled",
            target_type="revision",
            target_id=None,
            actor=user,
            actor_name=user.username,
            target_title=f"Patrol Page {index}",
            details={"revision_id": index + 1, "patrolled": True},
        )
    client = Client()
    client.force_login(user)

    first = client.get("/special/log/patrol/").content.decode()
    second = client.get("/special/log/patrol/", {"page": 2}).content.decode()

    assert first.count("Patrol Page ") == 50
    assert second.count("Patrol Page ") == 5


def test_dedicated_log_query_count_is_constant(user):
    """Bulk page decoration keeps dedicated log queries flat as rows grow."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.core.services.moves import move_page

    def add_move(index: int) -> None:
        page = make_page(title=f"Perf Move Origin {index}", author=user)
        move_page(
            page_id=page.pk,
            new_title=f"Perf Move Target {index}",
            author=user,
            base_revid=_base(page),
            reason="perf",
        )

    for index in range(2):
        add_move(index)
    client = Client()
    client.force_login(user)
    client.get("/special/log/move/")

    with CaptureQueriesContext(connection) as first:
        assert client.get("/special/log/move/").status_code == 200
    for index in range(2, 5):
        add_move(index)
    with CaptureQueriesContext(connection) as second:
        assert client.get("/special/log/move/").status_code == 200

    assert len(second) == len(first)


def test_unified_log_links_events_to_dedicated_logs(user):
    """The unified log's event cells point at the matching dedicated log."""
    page = make_page(title="Linked Delete Page", author=user)
    delete_page(page_id=page.pk, author=user, base_revid=_base(page))
    client = Client()
    client.force_login(user)

    body = client.get("/special/log/").content.decode()

    assert 'href="/special/log/delete/">page.deleted</a>' in body


def test_special_index_lists_dedicated_logs(user):
    """The special index exposes the unified and dedicated log pages."""
    client = Client()
    client.force_login(user)

    body = client.get("/special/").content.decode()

    assert "Deletion log" in body
    assert 'href="/special/log/move/"' in body


def test_dedicated_logs_render_only_their_events(user, settings, tmp_path):
    """Each dedicated log page contains its own events and no other type's rows."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.moves import move_page
    from apps.core.services.patrol import patrol_revision
    from apps.file.services.files import upload_file
    from apps.user.services.rights import change_user_groups

    settings.MEDIA_ROOT = str(tmp_path)
    reader = _reader()
    deleted = make_page(title="Event Delete Page", author=user)
    delete_page(page_id=deleted.pk, author=user, base_revid=_base(deleted))
    moved = make_page(title="Event Move Origin", author=user)
    move_page(
        page_id=moved.pk,
        new_title="Event Move Target",
        author=user,
        base_revid=_base(moved),
        create_redirect=False,
    )
    patrol_page = make_page(title="Event Patrol Page", author=user)
    patrol_revision(
        revision_id=make_revision(patrol_page, main="patrol me", author=reader).pk,
        actor=user,
    )
    upload_file(
        uploaded_file=SimpleUploadedFile("Event Upload.txt", b"x"),
        author=user,
    )
    blocked = make_user(username="event-block-user")
    block_user(target=blocked, blocked_by=user)
    rights_target = make_user(username="event-rights-user")
    rights_target.groups.add(Group.objects.get(name="user"))
    change_user_groups(target=rights_target, actor=user, add={"sysop"})

    client = Client()
    client.force_login(user)

    markers = {
        "delete": "Event Delete Page",
        "move": "Event Move Target",
        "patrol": "Event Patrol Page",
        "upload": "Event Upload.txt",
        "block": "event-block-user",
        "rights": "event-rights-user",
    }
    bodies = {
        log_type: client.get(f"/special/log/{log_type}/").content.decode() for log_type in markers
    }
    for log_type, marker in markers.items():
        assert marker in bodies[log_type]
        for other_type, other_marker in markers.items():
            if other_type != log_type:
                assert other_marker not in bodies[log_type]


def test_dedicated_logs_anonymous_visibility(user):
    """Anonymous readers see public logs and cannot open the block log."""
    from apps.core.services.moves import move_page

    page = make_page(title="Anon Move Origin", author=user)
    move_page(
        page_id=page.pk,
        new_title="Anon Move Target",
        author=user,
        base_revid=_base(page),
        create_redirect=False,
    )
    deleted = make_page(title="Anon Delete Page", author=user)
    delete_page(page_id=deleted.pk, author=user, base_revid=_base(deleted))

    client = Client()

    assert client.get("/special/log/move/").status_code == 200
    assert "Anon Move Target" in client.get("/special/log/move/").content.decode()
    assert client.get("/special/log/delete/").status_code == 200
    assert "Anon Delete Page" not in client.get("/special/log/delete/").content.decode()
    assert client.get("/special/log/block/").status_code == 403
