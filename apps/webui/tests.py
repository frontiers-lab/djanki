"""Tests for browser-facing wiki routes."""

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.constants import SlotRole
from apps.core.services.moves import move_page
from apps.core.services.pages import create_page, edit_page
from apps.core.services.revisions import get_revision_state
from apps.interface.services.messages import clear_interface_cache
from apps.user.models import Watch
from apps.user.services.watchlist import is_watching, watch_page

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_interface_cache():
    """Keep the process-wide interface cache out of neighboring tests."""
    clear_interface_cache()
    yield
    clear_interface_cache()


def test_django_admin_is_not_routed():
    """The Django admin is not part of the public surface."""
    assert Client().get("/admin/").status_code == 404


def test_page_view_renders_escaped_main_content(user):
    """Page content is rendered as escaped HTML."""
    create_page(
        title="Browser Page",
        main_content="<script>alert('unsafe')</script>",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Browser_Page")

    assert response.status_code == 200
    assert b"&lt;script&gt;" in response.content
    assert b"<script>" not in response.content


def test_page_view_renders_wikitext_markup(user):
    """Native pages render Markdown, including CJK-safe emphasis and wiki links."""
    create_page(
        title="Markup Page",
        main_content="# History\nSee [[Other Page|the other]] and **粗体**.",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Markup_Page")

    assert response.status_code == 200
    assert b"<h1>History</h1>" in response.content
    # Other Page does not exist, so the Markdown wiki link is a red link,
    # exactly like the wikitext path (ADR 0077).
    assert b'<a class="new" href="/wiki/Other_Page">the other</a>' in response.content
    assert "<strong>粗体</strong>" in response.content.decode()
    assert b"[[Other Page|the other]]" not in response.content


def test_alias_and_redirect_titles_permanently_redirect(user):
    """Aliases and moved-page redirects point to the canonical page URL."""
    page = create_page(
        title="Browser Main",
        main_content="Content",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Browser Main", "aliases": ["Browser Alias"]},
        },
    ).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    move_page(
        page_id=page.pk,
        new_title="Browser Target",
        author=user,
        base_revid=base_revid,
    )
    client = Client()
    client.force_login(user)

    alias_response = client.get("/wiki/Browser_Alias")
    moved_response = client.get("/wiki/Browser_Main")

    assert alias_response.status_code == 301
    assert moved_response.status_code == 301
    assert alias_response["Location"] == moved_response["Location"]
    assert "Browser%20Target" in moved_response["Location"]


def test_edit_view_creates_revision_and_redirects_to_page(user):
    """A permitted page edit uses the core service and redirects canonically."""
    page = create_page(title="Editable Page", main_content="Before", author=user).value
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Editable_Page",
        {
            "main": "After",
            "base_revid": page.current_revision_id,
            "comment": "Updated text",
        },
    )

    page.refresh_from_db()
    assert response.status_code == 302
    assert response["Location"] == "/wiki/Editable%20Page"
    current_revision = page.current_revision
    assert current_revision is not None
    assert get_revision_state(current_revision)[SlotRole.MAIN].text == "After"
    page_response = client.get("/wiki/Editable_Page")
    assert page_response.status_code == 200
    assert b'href="/edit/Editable%20Page"' in page_response.content


def test_edit_view_rejects_stale_revision_without_overwriting(user):
    """Stale browser submissions preserve the submitted draft and do not write."""
    page = create_page(title="Conflict Page", main_content="Original", author=user).value
    stale_revid = page.current_revision_id
    assert stale_revid is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=stale_revid,
        main="Newer saved text",
    )
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Conflict_Page",
        {"main": "My draft", "base_revid": stale_revid, "comment": ""},
    )

    page.refresh_from_db()
    assert response.status_code == 409
    assert b"My draft" in response.content
    current_revision = page.current_revision
    assert current_revision is not None
    assert get_revision_state(current_revision)[SlotRole.MAIN].text == "Newer saved text"


def test_edit_view_forbids_user_without_edit_permission(plain_user, user):
    """A signed-in reader without edit permission cannot access the edit form."""
    create_page(title="Restricted Edit", main_content="Text", author=user)
    client = Client()
    client.force_login(plain_user)

    response = client.get("/edit/Restricted_Edit")

    assert response.status_code == 403


def test_home_redirects_to_main_page(user):
    """``/`` is the wiki's main page, not a separate hub."""
    create_page(title="Main Page", main_content="Welcome", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/")
    followed = client.get("/", follow=True)

    assert response.status_code == 302
    assert response["Location"] == "/wiki/Main%20Page"
    assert followed.status_code == 200
    assert b"Welcome" in followed.content


def test_home_redirects_to_a_missing_main_page(user):
    """A wiki without a main page sends ``/`` to the page's create affordance."""
    create_page(title="Beta Page", main_content="B", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/")

    assert response.status_code == 302
    assert response["Location"] == "/wiki/Main%20Page"
    assert client.get("/", follow=True).status_code == 404


def test_home_uses_djanki_mainpage(user):
    """``Djanki:Mainpage`` chooses which page is the site home."""
    create_page(title="Djanki:Mainpage", main_content="Home", author=user)
    create_page(title="Home", main_content="Configured home", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/")

    assert response.status_code == 302
    assert response["Location"] == "/wiki/Home"


def test_home_uses_legacy_mediawiki_mainpage(user):
    """A legacy ``MediaWiki:Mainpage`` page still chooses the site home."""
    create_page(title="MediaWiki:Mainpage", main_content="Home", author=user)
    create_page(title="Home", main_content="Configured home", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/")

    assert response.status_code == 302
    assert response["Location"] == "/wiki/Home"


def test_home_respects_the_read_policy(user):
    """The main page is unavailable when anonymous read is disabled."""
    from apps.core.models.site import SiteConfig

    create_page(title="Hidden Index", main_content="Text", author=user)
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save(update_fields=["anonymous_read"])

    response = Client().get("/", follow=True)

    assert response.status_code == 404


def test_diff_view_renders_prev_and_explicit_ranges(user):
    """``diff=prev`` and explicit revision ranges both render a unified diff."""
    page = create_page(title="Diff Page", main_content="One\n", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    second_revid = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first_revid,
        main="Two\nLine\n",
    ).value.pk
    client = Client()
    client.force_login(user)

    previous = client.get("/wiki/Diff_Page", {"diff": "prev", "oldid": str(second_revid)})
    explicit = client.get("/wiki/Diff_Page", {"diff": str(second_revid), "oldid": str(first_revid)})

    assert previous.status_code == 200
    assert b"-One" in previous.content
    assert b"+Two" in previous.content
    assert explicit.status_code == 200
    assert b"+Line" in explicit.content


def test_diff_view_rejects_cross_page_and_parentless_ranges(user):
    """A revision from another page, or ``prev`` on the first revision, is a 404."""
    first = create_page(title="Diff One", main_content="One", author=user).value
    second = create_page(title="Diff Two", main_content="Two", author=user).value
    client = Client()
    client.force_login(user)

    cross_page = client.get(
        "/wiki/Diff_One",
        {"diff": str(second.current_revision_id), "oldid": str(first.current_revision_id)},
    )
    parentless = client.get(
        "/wiki/Diff_One",
        {"diff": "prev", "oldid": str(first.current_revision_id)},
    )

    assert cross_page.status_code == 404
    assert parentless.status_code == 404


def test_file_description_page_and_rendered_file_link(user, settings, tmp_path):
    """File links resolve to a description page with metadata and download."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Info.txt", b"metadata"),
        author=user,
    )
    create_page(title="File Host", main_content="[[File:Info.txt]]", author=user)
    client = Client()
    client.force_login(user)

    page_response = client.get("/wiki/File_Host")
    file_response = client.get("/wiki/File:Info.txt")

    assert b'<img src="/api/v1/files/' in page_response.content
    assert b'alt="Info.txt"' in page_response.content
    assert file_response.status_code == 200
    assert b"File:Info.txt" in file_response.content
    assert b"/api/v1/files/" in file_response.content
    assert b"metadata" not in file_response.content


def test_page_view_renders_thumbnails_for_linked_uploads(user, settings, tmp_path):
    """Thumbnail parameters become a figure with a caption."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Thumb.txt", b"data"),
        author=user,
    )
    create_page(
        title="Thumb Host",
        main_content="[[File:Thumb.txt|thumb|120px|A caption]]",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Thumb_Host")

    assert b"<figure>" in response.content
    assert b'alt="A caption"' in response.content
    assert b'width="120"' in response.content
    assert b"<figcaption>A caption</figcaption>" in response.content


def test_missing_file_description_page_is_404(user):
    """A File title without a stored record is a 404."""
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/File:Missing.png")

    assert response.status_code == 404


def test_page_view_oldid_redirects_to_the_revision_permalink(user):
    """``?oldid=`` resolves to the canonical revision permalink."""
    page = create_page(title="Oldid Page", main_content="One", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=first_revid, main="Two")
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Oldid_Page", {"oldid": str(first_revid)})

    assert response.status_code == 302
    assert response["Location"] == f"/r/{first_revid}"


def test_page_view_rejects_cross_page_and_missing_oldid(user):
    """A revision from another page, or a missing revision, is a 404."""
    first = create_page(title="Oldid One", main_content="One", author=user).value
    second = create_page(title="Oldid Two", main_content="Two", author=user).value
    client = Client()
    client.force_login(user)

    cross_page = client.get("/wiki/Oldid_One", {"oldid": str(second.current_revision_id)})
    missing = client.get("/wiki/Oldid_One", {"oldid": "999999"})

    assert first.pk != second.pk
    assert cross_page.status_code == 404
    assert missing.status_code == 404


def test_history_view_lists_revisions_and_links_permalinks(user):
    """The history route lists every revision with a permalink."""
    page = create_page(title="History Page", main_content="One", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=first_revid, main="Two")
    client = Client()
    client.force_login(user)

    response = client.get("/history/History_Page")

    assert response.status_code == 200
    assert f"/r/{first_revid}".encode() in response.content
    assert b"#2" in response.content
    assert b"#1" in response.content


def test_history_rows_show_main_size_and_parent_delta(user):
    """History rows carry the main-slot size and a signed parent delta."""
    page = create_page(title="Size Page", main_content="abc", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=first_revid, main="abcde")
    client = Client()
    client.force_login(user)

    response = client.get("/history/Size_Page")

    assert response.status_code == 200
    rows = {row["revision"].page_rev_number: row for row in response.context["rows"]}
    assert rows[1]["main_size"] == 3
    assert rows[1]["byte_change"] == 3
    assert rows[1]["is_new"] is True
    assert rows[2]["main_size"] == 5
    assert rows[2]["byte_change"] == 2
    assert rows[2]["is_new"] is False
    assert b"+2" in response.content
    assert b"new" in response.content


def test_revision_permalink_shows_size_and_delta(user):
    """A revision permalink shows the main-slot size and its parent delta."""
    page = create_page(title="Permalink Size", main_content="abc", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    edited = edit_page(page_id=page.pk, author=user, base_revid=first_revid, main="abcde").value
    client = Client()
    client.force_login(user)

    response = client.get(f"/r/{edited.pk}")

    assert response.status_code == 200
    assert response.context["main_size"] == 5
    assert response.context["byte_change"] == 2
    assert response.context["byte_change_label"] == "+2"


def test_revision_permalink_labels_first_revision_new(user):
    """The first revision has no parent, so its delta label is ``new``."""
    page = create_page(title="First Size", main_content="abc", author=user).value
    client = Client()
    client.force_login(user)

    response = client.get(f"/r/{page.current_revision_id}")

    assert response.status_code == 200
    assert response.context["byte_change"] == 3
    assert response.context["byte_change_label"] == "new"

    """A revision permalink renders its rendered main slot and metadata."""
    page = create_page(title="Permalink Page", main_content="# H\nBody", author=user).value
    client = Client()
    client.force_login(user)

    response = client.get(f"/r/{page.current_revision_id}")

    assert response.status_code == 200
    assert b"<h1>H</h1>" in response.content
    assert b"Revision" in response.content


def test_recent_changes_lists_visible_revisions(user):
    """The recent-changes route lists the newest visible revisions."""
    create_page(title="Changes Page", main_content="Text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")

    assert response.status_code == 200
    assert b"Changes Page" in response.content
    assert b'class="rc-filters"' in response.content
    assert b'name="days"' in response.content
    assert b"rev " not in response.content


def test_search_view_renders_results_and_empty_form(user):
    """The search route renders a form and, for a query, matching pages."""
    create_page(title="Searchable Page", main_content="A lighthouse stands here", author=user)
    client = Client()
    client.force_login(user)

    form = client.get("/search/")
    results = client.get("/search/", {"q": "lighthouse"})

    assert form.status_code == 200
    assert b'name="q"' in form.content
    assert results.status_code == 200
    assert b"Searchable Page" in results.content
    assert b"lighthouse" in results.content


def test_search_view_highlights_terms_without_trusting_content(user):
    """Results mark matched terms and escape content HTML and quotes."""
    create_page(
        title="Lighthouse Page",
        main_content='A lighthouse said "hello" and <script>alert(1)</script> here',
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/search/", {"q": "lighthouse"})
    body = response.content.decode()

    assert response.status_code == 200
    assert "<mark>Lighthouse</mark>" in body
    assert "<mark>lighthouse</mark>" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body
    assert "&quot;hello&quot;" in body


def test_search_view_filters_by_namespace(user):
    """The search form filters by namespace and reflects the selected option."""
    create_page(
        title="Ordinary article",
        main_content="namespace web token",
        author=user,
    )
    create_page(
        title="Template:Namespace web template",
        main_content="namespace web token",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/search/", {"q": "namespace web token", "namespace": "10"})

    assert response.status_code == 200
    assert b"Namespace web template" in response.content
    assert b"Ordinary article" not in response.content
    assert b'name="namespace"' in response.content
    assert b'name="namespace" value="10" checked' in response.content


def test_search_view_preserves_namespace_across_pages(user):
    """Pagination links carry the active namespace filter."""
    for index in range(51):
        create_page(
            title=f"Paginated {index}",
            main_content="pagination token",
            author=user,
        )
    client = Client()
    client.force_login(user)

    response = client.get(
        "/search/",
        {"q": "pagination token", "namespace": "0"},
    )

    assert response.status_code == 200
    assert b"q=pagination+token&amp;namespace=0&amp;page=2" in response.content


def test_search_view_offers_did_you_mean_for_misspelled_query(user):
    """A query with no hits renders close active titles as suggestions."""
    create_page(
        title="Lighthouse keeper",
        main_content="A title page",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/search/", {"q": "Lighhouse keeper"})

    assert response.status_code == 200
    assert b"Nothing matches" in response.content
    assert b"Did you mean:" in response.content
    assert b"Lighthouse keeper" in response.content


def test_page_view_links_to_history_and_navigation(user):
    """Rendered pages expose history, search and recent-changes links."""
    create_page(title="Navigation Page", main_content="Text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Navigation_Page")

    assert b"/history/Navigation%20Page" in response.content
    assert b"/search/" in response.content
    assert b"/recent-changes/" in response.content


def test_unknown_revision_permalink_is_404(user):
    """A missing revision id returns 404."""
    client = Client()
    client.force_login(user)

    response = client.get("/r/999999")

    assert response.status_code == 404


def test_webui_watch_toggle_and_watchlist(user):
    """The page watch button toggles the watchlist page."""
    create_page(title="Browser Watch", main_content="Text", author=user)
    client = Client()
    client.force_login(user)

    watched = client.post("/watch/Browser_Watch", {"action": "watch"})
    listing = client.get("/watchlist/")
    unwatched = client.post("/watch/Browser_Watch", {"action": "unwatch"})
    empty = client.get("/watchlist/")

    assert watched.status_code == 302
    assert b"Browser Watch" in listing.content
    assert unwatched.status_code == 302
    assert b"No watched pages." in empty.content


def test_webui_watchlist_requires_login(user):
    """Anonymous visitors are sent away from the watchlist."""
    response = Client().get("/watchlist/")

    assert response.status_code == 403


def test_webui_raw_watchlist_adds_removes_and_clears(user):
    """The raw editor adds valid lines, reports failures, removes and clears."""
    page = create_page(title="Raw Browser", main_content="Text", author=user).value
    Watch.objects.filter(user=user).delete()
    client = Client()
    client.force_login(user)

    added = client.post(
        "/watchlist/raw/",
        {"titles": "Raw Browser\nMissing Nope\nBad|Title", "mode": "add"},
    )
    assert added.status_code == 200
    assert b"Raw Browser" in added.content
    assert b"Bad|Title" in added.content
    assert is_watching(user=user, page=page) is True

    removed = client.post(
        "/watchlist/raw/",
        {"titles": "Raw Browser", "mode": "remove"},
    )
    assert removed.status_code == 200
    assert is_watching(user=user, page=page) is False

    watch_page(user=user, page=page)
    cleared = client.post("/watchlist/", {"action": "clear"})
    assert cleared.status_code == 302
    assert Watch.objects.filter(user=user).count() == 0


def test_webui_watch_toggle_and_pages_form_set_expiry(user):
    """Both the page toggle and the watched-pages form accept an expiry."""
    page = create_page(title="Expiry Browser", main_content="Text", author=user).value
    Watch.objects.filter(user=user).delete()
    client = Client()
    client.force_login(user)

    watched = client.post("/watch/Expiry_Browser", {"action": "watch", "days": "7"})
    assert watched.status_code == 302
    watch = Watch.objects.get(user=user, page=page)
    assert watch.expires_at is not None
    assert watch.expires_at > timezone.now() + timedelta(days=6)

    renewed = client.post("/watchlist/pages/", {"page_id": page.pk, "days": "30"})
    assert renewed.status_code == 302
    watch.refresh_from_db()
    assert watch.expires_at > timezone.now() + timedelta(days=29)

    cleared = client.post("/watchlist/pages/", {"page_id": page.pk, "action": "clear"})
    assert cleared.status_code == 302
    watch.refresh_from_db()
    assert watch.expires_at is None


def test_webui_watchlist_since_last_visit_and_mark_seen(user):
    """The watermark toggle shows only newer rows and ``seen`` advances it."""
    from apps.user.services.preferences import touch_watchlist_visit, watchlist_defaults

    page = create_page(
        title="Watermark Browser",
        main_content="one",
        author=user,
        comment="first edit",
    ).value
    Watch.objects.filter(user=user).delete()
    watch_page(user=user, page=page)
    client = Client()
    client.force_login(user)

    initial = client.get("/watchlist/")
    assert b"Since my last visit" not in initial.content

    touch_watchlist_visit(user)
    assert page.current_revision_id is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        main="two",
        comment="second edit",
    )

    since = client.get("/watchlist/?since=last")
    assert b"second edit" in since.content
    assert b"first edit" not in since.content

    all_changes = client.get("/watchlist/")
    assert b"first edit" in all_changes.content

    seen = client.post("/watchlist/", {"action": "seen"})
    assert seen.status_code == 302
    assert watchlist_defaults(user)["last_visit"] is not None

    after_seen = client.get("/watchlist/?since=last")
    assert b"second edit" not in after_seen.content


def test_webui_watchlist_feed_token_and_visibility(user):
    """The token feed exposes watched pages only and stops after revocation."""
    from apps.user.services.watchlist import (
        issue_watchlist_feed_token,
        revoke_watchlist_feed_token,
    )

    page = create_page(
        title="Feed Browser",
        main_content="feed body",
        author=user,
        comment="feed edit",
    ).value
    hidden = create_page(
        title="Hidden Feed",
        main_content="secret",
        author=user,
        comment="hidden edit",
    ).value
    create_page(
        title="Unwatched Feed",
        main_content="elsewhere",
        author=user,
        comment="unwatched edit",
    )
    Watch.objects.filter(user=user).delete()
    watch_page(user=user, page=page)
    watch_page(user=user, page=hidden)
    hidden_revision = hidden.current_revision
    assert hidden_revision is not None
    hidden_revision.suppressed = True
    hidden_revision.save(update_fields=["suppressed"])

    token = issue_watchlist_feed_token(user=user)
    client = Client()

    feed = client.get(f"/watchlist/feed/{token}/")
    assert feed.status_code == 200
    assert b"Feed Browser" in feed.content
    assert b"Hidden Feed" not in feed.content
    assert b"Unwatched Feed" not in feed.content

    assert client.get("/watchlist/feed/not-a-real-token/").status_code == 404
    revoke_watchlist_feed_token(user=user)
    assert client.get(f"/watchlist/feed/{token}/").status_code == 404


def test_webui_watchlist_row_actions_follow_permissions(user, plain_user):
    """Patrol and rollback controls render only for permitted readers."""
    from django.contrib.auth.models import Group
    from tests.factories import make_user

    editor = make_user(username="action-editor")
    editor.groups.add(Group.objects.get(name="user"))
    page = create_page(
        title="Action Browser",
        main_content="action",
        author=editor,
        comment="action edit",
    ).value
    Watch.objects.filter(user=user).delete()
    watch_page(user=user, page=page)
    privileged = Client()
    privileged.force_login(user)
    privileged_body = privileged.get("/watchlist/").content
    assert b"/patrol/" in privileged_body
    assert b"/rollback/" in privileged_body

    plain_user.groups.add(Group.objects.get(name="user"))
    Watch.objects.filter(user=plain_user).delete()
    watch_page(user=plain_user, page=page)
    plain = Client()
    plain.force_login(plain_user)
    plain_body = plain.get("/watchlist/").content
    assert b"/patrol/" not in plain_body
    assert b"/rollback/" not in plain_body


def test_webui_raw_watchlist_normalizes_failures_and_watches_linked_pages(user):
    """Invalid lines show their normalized title and links can be watched in bulk."""
    from tests.factories import make_page

    target = make_page(title="Linked Target", author=user)
    make_page(title="Linked Source", main="[[Linked Target]] [[Missing Target]]", author=user)
    Watch.objects.filter(user=user).delete()
    client = Client()
    client.force_login(user)

    invalid = client.post("/watchlist/raw/", {"titles": "missing target", "mode": "add"})
    assert invalid.status_code == 200
    assert b"Missing target" in invalid.content
    assert b"No such page" in invalid.content

    linked = client.post(
        "/watchlist/raw/",
        {"action": "watch_linked", "source": "Linked Source"},
    )
    assert linked.status_code == 200
    assert b"Linked Target" in linked.content
    assert is_watching(user=user, page=target) is True


def test_missing_page_offers_creation_and_creates_markdown(user):
    """A missing title links to the editor, which creates a Markdown page."""
    client = Client()
    client.force_login(user)

    missing = client.get("/wiki/Brand New Page")
    form = client.get("/edit/Brand New Page")
    created = client.post(
        "/edit/Brand New Page",
        {"main": "# New page", "base_revid": 0, "comment": "create"},
    )

    assert missing.status_code == 404
    assert b"Create this page" in missing.content
    assert form.status_code == 200
    assert created.status_code == 302

    from apps.core.models.page import Page

    page = Page.objects.get(
        title_bindings__display_title="Brand New Page",
        title_bindings__released_at__isnull=True,
    )
    assert page.current_revision is not None
    assert page.current_revision.slots.get(role="main").content.content_model == "markdown"
    rendered = client.get("/wiki/Brand_New_Page")
    assert b"<h1>New page</h1>" in rendered.content


def test_anonymous_cannot_create_pages(user):
    """Creation follows the edit permission."""
    response = Client().post(
        "/edit/Anonymous Page",
        {"main": "Text", "base_revid": 0, "comment": ""},
    )

    assert response.status_code == 403


def test_category_page_lists_visible_members(user):
    """A category page lists member pages even without a description page."""
    create_page(
        title="Member Page",
        main_content="Text",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Member Page", "aliases": []},
            "categories": ["Test Category"],
            "infobox": {},
        },
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Category:Test_Category")

    assert response.status_code == 200
    assert b"Pages in this category" in response.content
    assert b"Member Page" in response.content
    assert b"Edit category description" in response.content


def test_upload_view_stores_a_file_and_redirects(user, settings, tmp_path):
    """The browser upload form stores the file and opens its description page."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {
            "file": SimpleUploadedFile("Browser.txt", b"content"),
            "title": "Browser Upload.txt",
            "comment": "from browser",
        },
    )

    assert response.status_code == 302
    assert response["Location"].startswith("/wiki/File")
    from apps.file.models import File

    assert File.objects.filter(title="Browser Upload.txt").exists()


def test_upload_view_requires_permission(plain_user):
    """Anonymous and unprivileged users cannot upload."""
    response = Client().get("/upload/")

    assert response.status_code == 403


def test_mediawiki_style_query_actions_alias_the_native_routes(user):
    """?action=edit/history works for MediaWiki compatibility without collisions."""
    create_page(title="Query Action", main_content="Body", author=user)
    create_page(title="sth/edit", main_content="Child body", author=user)
    client = Client()
    client.force_login(user)

    edited = client.get("/wiki/Query_Action?action=edit")
    history = client.get("/wiki/Query_Action?action=history")
    collision = client.get("/wiki/sth/edit?action=edit")

    assert edited.status_code == 200
    assert b"Body" in edited.content
    assert history.status_code == 200
    assert collision.status_code == 200
    assert b"Child body" in collision.content


def test_page_titles_can_contain_action_like_suffixes(user):
    """A page named ``sth/edit`` renders instead of opening sth's editor."""
    create_page(title="sth", main_content="Parent page", author=user)
    create_page(title="sth/edit", main_content="# Child page", author=user)
    client = Client()
    client.force_login(user)

    viewed = client.get("/wiki/sth/edit")
    edited = client.get("/edit/sth/edit")

    assert b"<h1>Child page</h1>" in viewed.content
    assert b"Parent page" not in viewed.content
    assert edited.status_code == 200
    assert b"Child page" in edited.content


def test_paragraph_review_page_and_lock(user):
    """The paragraph UI lists paragraphs and can claim/release a lock."""
    from apps.core.models import ParagraphLock

    page = create_page(
        title="Paragraph Page",
        main_content="First paragraph\n\nSecond paragraph",
        author=user,
    ).value
    client = Client()
    client.force_login(user)

    response = client.get("/paragraphs/Paragraph_Page")
    assert response.status_code == 200
    assert b"First paragraph" in response.content

    claimed = client.post(
        "/paragraphs/Paragraph_Page/lock",
        {"action": "claim", "paragraph_index": "0"},
    )
    assert claimed.status_code == 302
    assert ParagraphLock.objects.filter(
        page=page, paragraph_index=0, released_at__isnull=True
    ).exists()

    released = client.post(
        "/paragraphs/Paragraph_Page/lock",
        {"action": "release", "paragraph_index": "0"},
    )
    assert released.status_code == 302
    assert not ParagraphLock.objects.filter(
        page=page, paragraph_index=0, released_at__isnull=True
    ).exists()


def test_paragraph_proposal_decide_and_apply(user):
    """The paragraph UI can adopt a proposal item and apply the proposal."""
    from apps.core.services.paragraphs import ParagraphOp
    from apps.core.services.proposals import submit_paragraph_edit

    page = create_page(title="Proposal Page", main_content="Original", author=user).value
    base_revid = page.current_revision_id
    assert base_revid is not None
    edit_page(page_id=page.pk, author=user, base_revid=base_revid, main="Current")
    result = submit_paragraph_edit(
        page_id=page.pk,
        author=user,
        base_revid=base_revid,
        paragraphs=[ParagraphOp(index=0, text="Proposed")],
    )
    assert result.proposal is not None
    proposal = result.proposal
    item = proposal.items.first()
    assert item is not None

    client = Client()
    client.force_login(user)
    decided = client.post(
        f"/paragraphs/Proposal_Page/proposals/{proposal.pk}/decide",
        {"item_id": str(item.pk), "decision": "adopted"},
    )
    assert decided.status_code == 302
    item.refresh_from_db()
    assert item.decision == "adopted"

    applied = client.post(f"/paragraphs/Proposal_Page/proposals/{proposal.pk}/apply")
    assert applied.status_code == 302
    proposal.refresh_from_db()
    assert proposal.status == "applied"


def test_special_index_and_listing_render(user):
    """The special index and a registered listing render for readers."""
    create_page(title="Visible Special", main_content="[[Gone]]", author=user)
    client = Client()
    client.force_login(user)

    assert client.get("/special/").status_code == 200
    response = client.get("/special/new-pages/")

    assert response.status_code == 200
    assert b"Visible Special" in response.content


def test_special_listing_requires_read(plain_user):
    """A caller without core.read is rejected."""
    client = Client()
    client.force_login(plain_user)

    assert client.get("/special/new-pages/").status_code == 403


def test_unknown_special_listing_is_404(user):
    """An unregistered slug is not a listing."""
    client = Client()
    client.force_login(user)

    assert client.get("/special/nope/").status_code == 404


def test_login_signs_in_and_returns_to_the_requested_page(user):
    """A valid credential starts a session and honours a safe ``next``."""
    user.set_password("long-enough-password")
    user.save()
    client = Client()

    response = client.post(
        "/login/",
        {"username": user.username, "password": "long-enough-password", "next": "/recent-changes/"},
    )

    assert response.status_code == 302
    assert response["Location"] == "/recent-changes/"
    assert client.get("/watchlist/").status_code == 200


def test_login_rejects_a_wrong_password(user):
    """A wrong password leaves the reader signed out and explains why."""
    user.set_password("long-enough-password")
    user.save()
    client = Client()

    response = client.post("/login/", {"username": user.username, "password": "wrong"})

    assert response.status_code == 200
    assert b"do not match" in response.content
    assert client.get("/watchlist/").status_code == 403


def test_login_ignores_an_offsite_next_host(user):
    """``next`` never redirects off this host."""
    user.set_password("long-enough-password")
    user.save()
    client = Client()

    response = client.post(
        "/login/",
        {
            "username": user.username,
            "password": "long-enough-password",
            "next": "https://elsewhere.example/",
        },
    )

    assert response["Location"] == "/"


def test_logout_requires_post(user):
    """Signing out is a POST so a stray link cannot do it."""
    client = Client()
    client.force_login(user)

    assert client.get("/logout/").status_code == 405
    assert client.post("/logout/").status_code == 302


def test_registration_creates_an_account_and_signs_it_in():
    """Open registration creates the account, seeds the base group and signs in."""
    from apps.user.models import WikiUser
    from tests.factories import make_page

    make_page(title="Main Page", main="Welcome")
    client = Client()

    response = client.post(
        "/register/",
        {"username": "newcomer", "email": "", "password": "long-enough-password"},
    )

    assert response.status_code == 302
    newcomer = WikiUser.objects.get(username="newcomer")
    assert list(newcomer.groups.values_list("name", flat=True)) == ["user"]
    assert client.get("/watchlist/").status_code == 200
    # The signed-in reader must be able to read the home page, not just sign in.
    assert client.get("/", follow=True).status_code == 200


def test_registration_rejects_a_short_password():
    """The password policy is enforced before the user row is created."""
    from apps.user.models import WikiUser

    response = Client().post("/register/", {"username": "shorty", "email": "", "password": "abc"})

    assert response.status_code == 400
    assert not WikiUser.objects.filter(username="shorty").exists()


def test_registration_is_refused_when_the_site_closes_it():
    """A closed registration page explains itself and creates nothing."""
    from apps.core.models import SiteConfig
    from apps.user.models import WikiUser

    site = SiteConfig.get_solo()
    site.open_registration = False
    site.save()

    response = Client().post(
        "/register/",
        {"username": "latecomer", "email": "", "password": "long-enough-password"},
    )

    assert response.status_code == 400
    assert not WikiUser.objects.filter(username="latecomer").exists()
    assert b"Registration is closed" in response.content


def test_page_is_translated_for_chinese_readers(user):
    """The interface follows Accept-Language; the article text is untouched."""
    create_page(title="Locale Page", main_content="Body text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Locale_Page", HTTP_ACCEPT_LANGUAGE="zh-hans")

    assert response.status_code == 200
    body = response.content.decode()
    assert 'lang="zh-hans"' in body
    assert "编辑" in body
    assert "修订数" in body


def test_language_switch_keeps_the_reader_on_the_page(user):
    """Choosing a language is a POST that returns to the same URL in that language."""
    client = Client()

    response = client.post("/i18n/setlang/", {"language": "zh-hans", "next": "/recent-changes/"})

    assert response.status_code == 302
    assert response["Location"] == "/recent-changes/"
    assert "搜索" in client.get("/recent-changes/").content.decode()


def test_language_switch_is_available_in_the_footer(user):
    """Readers can change the interface language without signing in."""
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")

    assert b'class="lang-switch"' in response.content
    assert b'action="/i18n/setlang/"' in response.content
    assert b'name="language"' in response.content


def test_recent_changes_uses_compact_filters_and_readable_rows(user):
    """Recent changes leads with a compact filter bar and a scannable table."""
    create_page(title="Compact Page", main_content="Text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/recent-changes/")
    body = response.content.decode()

    assert 'class="rc-filters"' in body
    assert 'name="days"' in body
    assert "<select" in body
    assert "More filters" in body
    assert "Δ bytes" in body
    assert "rev " not in body


def test_special_index_translates_listing_metadata(user):
    """The special index translates section labels and listing titles."""
    client = Client()
    client.force_login(user)

    response = client.get("/special/", HTTP_ACCEPT_LANGUAGE="zh-hans")

    body = response.content.decode()
    assert "维护" in body
    assert "未使用文件" in body


def test_fragment_request_returns_only_the_content_region(user):
    """A History API request gets the same page without the document shell."""
    create_page(title="Fragment Page", main_content="Body text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Fragment_Page", HTTP_X_DJANKI_FRAGMENT="1")

    assert response.status_code == 200
    body = response.content.decode()
    assert "data-fragment" in body
    assert "<!doctype html>" not in body
    assert 'class="site-header"' not in body
    assert "Fragment Page" in body


def test_fragment_request_carries_the_document_title(user):
    """The client reads the new document title out of the fragment."""
    create_page(title="Titled Page", main_content="Body", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Titled_Page", HTTP_X_DJANKI_FRAGMENT="1")

    assert b'name="djanki-title" content="Titled Page' in response.content


def test_upload_form_stores_file_metadata(user, settings, tmp_path):
    """The browser upload form turns metadata fields into a description page."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.revisions import get_revision_state
    from apps.file.models import File
    from apps.file.services.description import description_page

    settings.MEDIA_ROOT = str(tmp_path)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {
            "file": SimpleUploadedFile("Browser Metadata.txt", b"content"),
            "title": "Browser Metadata.txt",
            "description": "From browser",
            "license": "CC0-1.0",
            "author": "Browser Author",
            "source": "https://example.org",
            "category": ["Manuals", "Guides"],
        },
    )

    assert response.status_code == 302
    record = File.objects.get(title="Browser Metadata.txt")
    page = description_page(record.title)
    assert page is not None
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["file"]["license"] == "CC0-1.0"
    assert properties["file"]["description"] == "From browser"
    assert properties["categories"] == ["Manuals", "Guides"]


def test_upload_page_offers_license_presets(user):
    """The upload form renders the license datalist and metadata inputs."""
    client = Client()
    client.force_login(user)

    response = client.get("/upload/")
    body = response.content.decode()

    assert 'list="license-options"' in body
    assert "CC-BY-4.0" in body


def test_file_description_page_renders_metadata_and_body(user, settings, tmp_path):
    """A description page renders facts, metadata, body and category links."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Described.txt", b"body"),
        author=user,
        main="**Hello**",
        description="A guide",
        license="CC-BY-4.0",
        categories=["Manuals"],
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/File:Described.txt")
    body = response.content.decode()

    assert "CC-BY-4.0" in body
    assert "A guide" in body
    assert "<strong>Hello</strong>" in body
    assert 'href="/wiki/Category:Manuals"' in body
    assert "/api/v1/files/" in body


def test_file_page_without_file_renders_notice(user):
    """A namespace-6 Page with no File row still renders its body."""
    create_page(title="Only Page.png", namespace=6, main_content="Body text", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/File:Only_Page.png")
    body = response.content.decode()

    assert response.status_code == 200
    assert "No file uploaded" in body
    assert "Body text" in body


def test_legacy_file_without_description_page_shows_create_link(user, settings, tmp_path):
    """A File row with no description page keeps the facts view and offers edit."""
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.file.models import File

    File.objects.create(
        title="Legacy.txt",
        namespace=6,
        storage_key="uploads/legacy",
        original_name="Legacy.txt",
        mime_type="text/plain",
        size=1,
        sha1="0" * 40,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/File:Legacy.txt")
    body = response.content.decode()

    assert response.status_code == 200
    assert "Create description" in body
    assert "/api/v1/files/" in body


def test_deleted_description_page_falls_back_to_facts(user, settings, tmp_path):
    """Deleting the description page leaves the file facts reachable."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.pages import delete_page
    from apps.file.services.description import description_page
    from apps.file.services.files import upload_file

    record = upload_file(
        uploaded_file=SimpleUploadedFile("Gone.txt", b"body"),
        author=user,
        description="Will be deleted",
    ).value
    page = description_page(record.title)
    assert page is not None
    assert page.current_revision_id is not None
    delete_page(page_id=page.pk, author=user, base_revid=page.current_revision_id)
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/File:Gone.txt")
    body = response.content.decode()

    assert response.status_code == 200
    assert "/api/v1/files/" in body
    assert "Create description" in body


def test_edit_file_page_updates_content_then_properties(user, settings, tmp_path):
    """File content and file metadata use their own editors and revisions."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.contrib.auth.models import Group
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.constants import SlotRole
    from apps.core.services.revisions import get_revision_state
    from apps.file.services.description import description_page
    from apps.file.services.files import upload_file
    from tests.factories import make_user

    record = upload_file(
        uploaded_file=SimpleUploadedFile("Doc.txt", b"body"),
        author=user,
        description="First description",
    ).value
    page = description_page(record.title)
    assert page is not None

    member = make_user(username="file-editor")
    member.groups.add(Group.objects.get(name="user"))
    client = Client()
    client.force_login(member)

    content_response = client.post(
        f"/edit/File:{record.title}",
        {
            "main": "New body",
            "base_revid": page.current_revision_id,
            "comment": "update body",
        },
    )
    assert content_response.status_code == 302
    page.refresh_from_db()
    content_revid = page.current_revision_id
    assert content_revid is not None

    response = client.post(
        f"/properties/File:{record.title}",
        {
            "base_revid": content_revid,
            "comment": "update properties",
            "alias": ["Doc Alias"],
            "license": "CC0-1.0",
            "description": "Updated",
            "author": "Me",
            "source": "https://example.org",
            "category": ["Manuals", "Guides"],
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    assert page.current_revision is not None
    state = get_revision_state(page.current_revision)
    assert state[SlotRole.MAIN].text == "New body"
    properties = state[SlotRole.PROPERTIES].as_json()
    assert properties["titles"]["aliases"] == ["Doc Alias"]
    assert properties["categories"] == ["Manuals", "Guides"]
    assert properties["file"]["license"] == "CC0-1.0"

    alias = client.get("/wiki/File:Doc_Alias")
    assert alias.status_code == 301
    assert alias["Location"].endswith("/wiki/File:Doc.txt")


def test_file_page_property_only_edit_creates_revision(user, settings, tmp_path):
    """Changing only metadata through the property editor still creates a revision."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.revisions import get_revision_state
    from apps.file.services.description import description_page
    from apps.file.services.files import upload_file

    record = upload_file(
        uploaded_file=SimpleUploadedFile("OnlyMeta.txt", b"body"),
        author=user,
        description="First description",
    ).value
    page = description_page(record.title)
    assert page is not None
    first_revision_id = page.current_revision_id
    client = Client()
    client.force_login(user)

    response = client.post(
        f"/properties/File:{record.title}",
        {
            "base_revid": first_revision_id,
            "comment": "metadata only",
            "license": "CC-BY-4.0",
            "description": "First description",
            "author": "",
            "source": "",
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    assert page.current_revision_id != first_revision_id
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["file"]["license"] == "CC-BY-4.0"


def test_create_file_description_page_then_edit_properties(user, settings, tmp_path):
    """Creating a bare File description page is content-only; metadata follows."""
    settings.MEDIA_ROOT = str(tmp_path)
    from apps.core.services.revisions import get_revision_state
    from apps.file.models import File
    from apps.file.services.description import description_page

    File.objects.create(
        title="New.txt",
        namespace=6,
        storage_key="uploads/new",
        original_name="New.txt",
        mime_type="text/plain",
        size=1,
        sha1="0" * 40,
    )
    client = Client()
    client.force_login(user)

    get_response = client.get("/edit/File:New.txt")
    assert get_response.status_code == 200
    assert b'name="main"' in get_response.content
    assert b'name="aliases"' not in get_response.content

    response = client.post(
        "/edit/File:New.txt",
        {
            "main": "Created body",
            "base_revid": 0,
            "comment": "create description",
        },
    )
    assert response.status_code == 302

    page = description_page("New.txt")
    assert page is not None
    assert page.current_revision_id is not None
    property_response = client.post(
        "/properties/File:New.txt",
        {
            "base_revid": page.current_revision_id,
            "comment": "set file properties",
            "alias": ["New Alias"],
            "license": "Public domain",
            "description": "Created",
            "author": "",
            "source": "",
            "category": ["Manuals"],
        },
    )
    assert property_response.status_code == 302

    page.refresh_from_db()
    assert page.current_revision is not None
    properties = get_revision_state(page.current_revision)["properties"].as_json()
    assert properties["titles"]["aliases"] == ["New Alias"]
    assert properties["categories"] == ["Manuals"]


def test_upload_view_without_edit_permission_returns_forbidden(plain_user, settings, tmp_path):
    """A metadata upload by a user who cannot edit is a permission response, not a crash."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.contrib.auth.models import Permission
    from django.core.files.uploadedfile import SimpleUploadedFile

    plain_user.user_permissions.add(Permission.objects.get(codename="upload_file"))
    client = Client()
    client.force_login(plain_user)

    response = client.post(
        "/upload/",
        {"file": SimpleUploadedFile("Denied.txt", b"x"), "description": "nope"},
    )

    assert response.status_code == 403


def test_upload_view_occupied_title_returns_error(user, settings, tmp_path):
    """Uploading metadata to a redirect-occupied title is a form error, not a crash."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.core.services.content import default_properties
    from apps.core.services.pages import create_page

    target = create_page(
        title="Redirect Target.txt", namespace=6, main_content="", author=user
    ).value
    properties = default_properties("Occupied.txt")
    properties["redirect"] = {"target_page_id": target.pk}
    create_page(
        title="Occupied.txt",
        namespace=6,
        main_content="#REDIRECT [[File:Redirect Target.txt]]",
        author=user,
        properties=properties,
    )
    client = Client()
    client.force_login(user)

    response = client.post(
        "/upload/",
        {
            "file": SimpleUploadedFile("x.txt", b"x"),
            "title": "Occupied.txt",
            "description": "nope",
        },
    )

    assert response.status_code == 400


def test_file_page_shows_watch_control(user, settings, tmp_path):
    """A signed-in reader can watch the file page from its actions."""
    settings.MEDIA_ROOT = str(tmp_path)
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.file.services.files import upload_file

    upload_file(
        uploaded_file=SimpleUploadedFile("Watch Me.txt", b"x"),
        author=user,
    )
    client = Client()
    client.force_login(user)

    body = client.get("/wiki/File:Watch_Me.txt").content.decode()

    assert "/watch/File:" in body
    assert 'name="action"' in body


def test_content_and_property_editors_are_separate(user):
    """The content editor does not render property fields; properties have their own URL."""
    create_page(title="Property Form", main_content="Body", author=user)
    client = Client()
    client.force_login(user)

    response = client.get("/edit/Property_Form")
    body = response.content.decode()

    assert response.status_code == 200
    assert 'name="main"' in body
    assert 'name="comment"' in body
    assert 'name="minor"' in body
    assert 'name="category"' not in body
    assert 'name="alias"' not in body
    assert 'name="infobox_key"' not in body
    assert "/properties/" in body


def test_properties_form_uses_add_remove_rows(user):
    """Categories, aliases and infobox entries are repeated rows, not JSON."""
    create_page(
        title="Property Rows",
        main_content="Body",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Property Rows", "aliases": ["Old Alias"]},
            "categories": ["People"],
            "infobox": {"location": "Coast"},
        },
    )
    client = Client()
    client.force_login(user)

    response = client.get("/properties/Property_Rows")
    body = response.content.decode()

    assert response.status_code == 200
    assert 'name="main"' not in body
    assert 'name="category" value="People"' in body
    assert 'name="remove_category"' in body
    assert 'name="alias" value="Old Alias"' in body
    assert 'name="remove_alias"' in body
    assert 'name="infobox_key" value="location"' in body
    assert 'name="infobox_value" value="Coast"' in body
    assert 'name="remove_infobox"' in body
    assert "Add category" in body


def test_property_editor_round_trips_category_sort_keys(user):
    """The editor renders and saves per-category and page-level sort keys."""
    page = create_page(
        title="Sorted Properties",
        main_content="Body",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Sorted Properties", "aliases": []},
            "categories": [{"title": "People", "sort_key": "P"}],
            "default_sort_key": "Page",
        },
    ).value
    client = Client()
    client.force_login(user)

    body = client.get("/properties/Sorted_Properties").content.decode()
    assert 'name="category_sort_key" value="P"' in body
    assert 'name="default_sort_key" value="Page"' in body

    base_revid = page.current_revision_id
    assert base_revid is not None
    response = client.post(
        "/properties/Sorted_Properties",
        {
            "base_revid": base_revid,
            "category": ["People"],
            "category_sort_key": ["Q"],
            "default_sort_key": "Other",
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision)[SlotRole.PROPERTIES].as_json()
    assert properties["categories"] == [{"title": "People", "sort_key": "Q"}]
    assert properties["default_sort_key"] == "Other"
    binding = page.category_bindings.get(released_at__isnull=True)
    assert binding.sort_key == "Q"


def test_module_pages_render_source_without_transclusion(user):
    """Module Lua source is shown verbatim and never expanded as wikitext."""
    create_page(
        title="Shown",
        namespace=828,
        main_content="local p = {}\nfunction p.text() return '{{Missing}}' end\nreturn p\n",
        author=user,
    )
    client = Client()
    client.force_login(user)

    response = client.get("/wiki/Module:Shown")

    assert response.status_code == 200
    body = response.content.decode()
    assert "{{Missing}}" in body


def test_hidden_categories_are_omitted_from_the_page_footer(user):
    """__HIDDENCAT__ hides a category from member pages but keeps the page notice."""
    create_page(
        title="Secret",
        namespace=14,
        main_content="Do not advertise this membership. __HIDDENCAT__",
        author=user,
    )
    create_page(
        title="Member Page",
        main_content="Body",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Member Page", "aliases": []},
            "categories": ["Category:Secret"],
        },
    )
    client = Client()
    client.force_login(user)

    member = client.get("/wiki/Member_Page").content.decode()
    assert 'href="/wiki/Category:Secret"' not in member

    category = client.get("/wiki/Category:Secret").content.decode()
    assert "Hidden category" in category

    editor = client.get("/properties/Member_Page").content.decode()
    assert 'name="category" value="Secret"' in editor


def test_editing_properties_creates_a_normal_revision(user):
    """A properties-only change is still an ordinary edit with a new revision."""
    page = create_page(title="Property Edit", main_content="Body", author=user).value
    first_revid = page.current_revision_id
    assert first_revid is not None
    client = Client()
    client.force_login(user)

    response = client.post(
        "/properties/Property_Edit",
        {
            "base_revid": first_revid,
            "comment": "add properties",
            "minor": "on",
            "category": ["People", "Stubs"],
            "alias": ["Property Alias"],
            "infobox_key": ["location"],
            "infobox_value": ["Coast"],
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    assert page.current_revision_id != first_revid
    assert page.revision_count == 2
    revision = page.current_revision
    assert revision is not None
    assert revision.minor is True
    state = get_revision_state(revision)
    assert state[SlotRole.MAIN].text == "Body"
    properties = state[SlotRole.PROPERTIES].as_json()
    assert properties["titles"]["aliases"] == ["Property Alias"]
    assert properties["categories"] == ["People", "Stubs"]
    assert properties["infobox"] == {"location": "Coast"}
    assert page.category_bindings.filter(released_at__isnull=True).count() == 2

    alias_response = client.get("/wiki/Property_Alias")
    assert alias_response.status_code == 301
    assert alias_response["Location"].endswith("/wiki/Property%20Edit")

    view = client.get("/wiki/Property_Edit")
    body = view.content.decode()
    assert "Categories" in body
    assert 'href="/wiki/Category:People"' in body


def test_removing_category_and_infobox_rows(user):
    """Checking Remove on a row releases the category and drops the infobox entry."""
    page = create_page(
        title="Categorized Edit",
        main_content="Body",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Categorized Edit", "aliases": []},
            "categories": ["Old Category"],
            "infobox": {"location": "Coast"},
        },
    ).value
    assert page.category_bindings.filter(released_at__isnull=True).count() == 1
    client = Client()
    client.force_login(user)

    response = client.post(
        "/properties/Categorized_Edit",
        {
            "base_revid": page.current_revision_id,
            "comment": "remove category and infobox entry",
            "category": ["Old Category"],
            "remove_category": ["0"],
            "infobox_key": ["location"],
            "infobox_value": ["Coast"],
            "remove_infobox": ["0"],
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    assert page.category_bindings.filter(released_at__isnull=True).count() == 0
    assert page.category_bindings.filter(released_at__isnull=False).count() == 1
    revision = page.current_revision
    assert revision is not None
    properties = get_revision_state(revision)[SlotRole.PROPERTIES].as_json()
    assert properties["categories"] == []
    assert properties["infobox"] == {}


def test_create_page_then_edit_properties(user):
    """Page creation is content-only; properties are added through their own editor."""
    from apps.core.services.titles import resolve_title

    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/New_Property_Page",
        {
            "main": "# New page",
            "base_revid": 0,
            "comment": "create with properties",
        },
    )
    assert response.status_code == 302

    page = resolve_title("New Property Page").page
    assert page.current_revision_id is not None
    property_response = client.post(
        "/properties/New_Property_Page",
        {
            "base_revid": page.current_revision_id,
            "comment": "set properties",
            "alias": ["New Property Alias"],
            "category": ["Manuals", "Guides"],
            "infobox_key": ["owner"],
            "infobox_value": ["Team"],
        },
    )
    assert property_response.status_code == 302

    alias_response = client.get("/wiki/New_Property_Alias")
    assert alias_response.status_code == 301
    body = client.get("/wiki/New_Property_Page").content.decode()
    assert 'href="/wiki/Category:Manuals"' in body
    assert 'href="/wiki/Category:Guides"' in body


def test_invalid_infobox_rows_are_rejected(user):
    """A blank infobox key is a form error and does not create a revision."""
    page = create_page(title="Bad Infobox", main_content="Body", author=user).value
    client = Client()
    client.force_login(user)

    response = client.post(
        "/properties/Bad_Infobox",
        {
            "base_revid": page.current_revision_id,
            "comment": "",
            "infobox_key": ["", "owner"],
            "infobox_value": ["x", "Team"],
        },
    )

    assert response.status_code == 400
    page.refresh_from_db()
    assert page.revision_count == 1


def test_category_page_separates_subcategories_and_member_pages(user):
    """A category page lists child categories apart from ordinary pages."""
    create_page(
        title="Grandparent Category",
        namespace=14,
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Grandparent Category", "aliases": []},
            "categories": [],
        },
    )
    create_page(
        title="Parent Category",
        namespace=14,
        main_content="Parent description",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Parent Category", "aliases": []},
            "categories": ["Grandparent Category"],
        },
    )
    create_page(
        title="Child Category",
        namespace=14,
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Child Category", "aliases": []},
            "categories": ["Parent Category"],
        },
    )
    create_page(
        title="Regular Member",
        main_content="Text",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Regular Member", "aliases": []},
            "categories": ["Parent Category"],
        },
    )
    client = Client()
    client.force_login(user)

    body = client.get("/wiki/Category:Parent_Category").content.decode()

    assert "Subcategories" in body
    assert "Child Category" in body
    assert "Pages in this category" in body
    assert "Regular Member" in body
    assert "Parent categories" in body
    assert 'href="/wiki/Category:Grandparent%20Category"' in body


def test_move_view_renames_page_and_creates_redirect(user):
    """The browser move form renames a page and leaves a redirect behind."""
    page = create_page(title="Move Source", main_content="Text", author=user).value
    client = Client()
    client.force_login(user)

    form = client.get("/move/Move_Source")
    assert form.status_code == 200
    assert b'name="new_title"' in form.content

    response = client.post(
        "/move/Move_Source",
        {
            "new_title": "Move Target",
            "reason": "rename",
            "create_redirect": "on",
        },
    )

    assert response.status_code == 302
    page.refresh_from_db()
    assert page.primary_title == "Move Target"
    redirect = client.get("/wiki/Move_Source")
    assert redirect.status_code == 301
    assert redirect["Location"].endswith("/wiki/Move%20Target")


def test_moving_a_category_updates_member_properties_through_the_browser(user):
    """Renaming a category page from the browser rewrites member category values."""
    create_page(
        title="Browser Category",
        namespace=14,
        main_content="",
        author=user,
    )
    member = create_page(
        title="Browser Member",
        main_content="",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Browser Member", "aliases": []},
            "categories": ["Browser Category"],
        },
    ).value
    client = Client()
    client.force_login(user)

    response = client.post(
        "/move/Category:Browser_Category",
        {
            "new_title": "Renamed Browser Category",
            "reason": "category rename",
            "create_redirect": "on",
        },
    )

    assert response.status_code == 302
    member.refresh_from_db()
    revision = member.current_revision
    assert revision is not None
    properties = get_revision_state(revision)[SlotRole.PROPERTIES].as_json()
    assert properties["categories"] == ["Category:Renamed Browser Category"]


def test_move_view_requires_move_permission(plain_user, user):
    """A reader without move rights cannot open the move form."""
    create_page(title="Restricted Move", main_content="Text", author=user)
    client = Client()
    client.force_login(plain_user)

    response = client.get("/move/Restricted_Move")

    assert response.status_code == 403


def test_create_page_redirects_to_the_editor(user):
    """The new-page form normalizes a title and opens its editor."""
    client = Client()
    client.force_login(user)

    assert client.get("/new/").status_code == 200
    response = client.post("/new/", {"title": "Fresh Page"})

    assert response.status_code == 302
    assert response["Location"] == "/edit/Fresh%20Page"


def test_create_page_sends_an_existing_title_to_its_page(user):
    """Typing a title that already exists goes there instead of creating a duplicate."""
    create_page(title="Known Page", main_content="Text", author=user).value
    client = Client()
    client.force_login(user)

    response = client.post("/new/", {"title": "Known Page"})

    assert response.status_code == 302
    assert response["Location"] == "/wiki/Known%20Page"


def test_create_page_requires_edit_permission(plain_user):
    """An account without edit rights cannot open the new-page form."""
    client = Client()
    client.force_login(plain_user)

    assert client.get("/new/").status_code == 403


def test_edit_preview_renders_without_saving(user):
    """The editor preview uses the render contract and creates no revision."""
    page = create_page(title="Preview Page", main_content="Original", author=user).value
    client = Client()
    client.force_login(user)

    response = client.post(
        "/edit/Preview%20Page/preview",
        {"main": "**bold** and a [[Known Page|link]]"},
    )

    assert response.status_code == 200
    assert "<strong>bold</strong>" in response.json()["html"]
    page.refresh_from_db()
    assert page.revision_count == 1


def test_edit_preview_requires_edit_permission(plain_user):
    """A reader without edit rights gets a JSON denial, not rendered content."""
    client = Client()
    client.force_login(plain_user)

    response = client.post("/edit/Any%20Page/preview", {"main": "Text"})

    assert response.status_code == 403
    assert "error" in response.json()


def test_tracking_categories_are_hidden_from_page_footers(user):
    """Server-managed tracking categories never appear in ordinary footers."""
    from apps.property.constants import (
        TRACKING_SCRIPT_ERRORS,
        TRACKING_TEMPLATE_LOOPS,
    )
    from apps.property.models import CategoryBinding

    create_page(title="Footer Loop A", namespace=10, main_content="a{{Footer Loop B}}", author=user)
    create_page(title="Footer Loop B", namespace=10, main_content="b{{Footer Loop A}}", author=user)
    tracked = create_page(
        title="Footer Tracked",
        main_content="{{Footer Loop A}}",
        author=user,
    ).value
    assert CategoryBinding.objects.filter(
        page=tracked,
        display_title=TRACKING_TEMPLATE_LOOPS,
        is_tracking=True,
        released_at__isnull=True,
    ).exists()

    create_page(
        title="Explicit Tracking",
        main_content="Body",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Explicit Tracking", "aliases": []},
            "categories": [f"Category:{TRACKING_SCRIPT_ERRORS}"],
        },
    )

    client = Client()
    client.force_login(user)
    for title in ("Footer_Tracked", "Explicit_Tracking"):
        body = client.get(f"/wiki/{title}").content.decode()
        assert TRACKING_TEMPLATE_LOOPS not in body
        assert TRACKING_SCRIPT_ERRORS not in body
