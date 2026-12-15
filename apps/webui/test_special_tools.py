"""Browser coverage for the tool special pages (ADR 0058)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.core.namespaces import TEMPLATE
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db

MERGE_URL = "/special/merge-history/"
COMPARE_URL = "/special/compare-pages/"
EXPAND_URL = "/special/expand-templates/"
PURGE_URL = "/special/purge/"
API_HELP_URL = "/special/api-help/"


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "tool-reader"):
    """Return an account that may read and edit but not delete."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def _page_with_revisions(title: str, texts: list[str], author):
    """Create a page with one revision per text and return both."""
    page = make_page(title=title, main=texts[0], author=author)
    current = page.current_revision
    assert current is not None
    revisions = [current]
    for text in texts[1:]:
        revisions.append(make_revision(page, main=text, author=author))
    page.refresh_from_db()
    return page, revisions


def test_special_index_links_read_tools(user):
    """Readers see the read-only tools and not the delete-gated merge page."""
    body = _login(_reader("tool-index-reader")).get(reverse("wiki-special-index")).content.decode()

    assert COMPARE_URL in body
    assert EXPAND_URL in body
    assert PURGE_URL in body
    assert API_HELP_URL in body
    assert MERGE_URL not in body

    manager_body = _login(user).get(reverse("wiki-special-index")).content.decode()
    assert MERGE_URL in manager_body


def test_merge_history_requires_delete_permission():
    """A user without core.delete_page cannot open the merge form."""
    response = _login(_reader("tool-merge-reader")).get(MERGE_URL)

    assert response.status_code == 403


def test_merge_history_get_lists_movable_revisions(user):
    """The lookup shows the source revisions older than its current revision."""
    source, revisions = _page_with_revisions("Merge UI Source", ["one", "two", "current"], user)
    destination = make_page(title="Merge UI Destination", main="dest", author=user)

    response = _login(user).get(
        MERGE_URL,
        {"source": "Merge UI Source", "destination": "Merge UI Destination"},
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "Merge UI Source" in body
    assert "Merge UI Destination" in body
    assert f'value="{revisions[0].pk}"' in body
    assert f'value="{revisions[1].pk}"' in body
    # The current revision is not movable.
    assert f'value="{source.current_revision_id}"' not in body
    assert str(destination.current_revision_id) in body


def test_merge_history_pages_cutoff_choices(user, monkeypatch):
    """Each page exposes only its own cutoff choices, in ascending order."""
    monkeypatch.setattr("apps.webui.views.special.PAGE_SIZE", 2)
    source, revisions = _page_with_revisions(
        "Source & split", ["one", "two", "three", "current"], user
    )
    make_page(title="Destination", main="dest", author=user)
    client = _login(user)
    query = {"source": "Source & split", "destination": "Destination"}
    first = client.get(MERGE_URL, query)
    following = client.get(MERGE_URL, {**query, "page": 2})
    assert list(first.context["revision_page"].object_list) == revisions[:2]
    assert list(following.context["revision_page"].object_list) == revisions[2:3]
    assert (
        "source=Source+%26+split&amp;destination=Destination&amp;page=2" in first.content.decode()
    )
    assert f'value="{source.current_revision_id}"' not in following.content.decode()


def test_merge_history_post_moves_revisions_and_redirects(user):
    """A valid POST merges the prefix and redirects to the destination history."""
    source, revisions = _page_with_revisions("Merge Post Source", ["one", "two", "current"], user)
    destination = make_page(title="Merge Post Destination", main="dest", author=user)
    base_revid = destination.current_revision_id

    response = _login(user).post(
        MERGE_URL,
        {
            "source": "Merge Post Source",
            "destination": "Merge Post Destination",
            "cutoff_revid": str(revisions[1].pk),
            "base_revid": str(base_revid),
            "reason": "merge it",
        },
    )

    assert response.status_code == 302
    assert response["Location"] == reverse(
        "wiki-history", kwargs={"title": "Merge Post Destination"}
    )
    source.refresh_from_db()
    destination.refresh_from_db()
    assert source.is_deleted is True
    assert source.revisions.count() == 1
    assert destination.revisions.count() == 3
    assert destination.current_revision_id == base_revid


def test_merge_history_post_rejects_a_stale_base_revision(user):
    """A stale destination revision is reported without moving anything."""
    source, revisions = _page_with_revisions(
        "Merge Conflict Source", ["one", "two", "current"], user
    )
    destination = make_page(title="Merge Conflict Destination", main="dest", author=user)
    stale = destination.current_revision_id
    make_revision(destination, main="dest changed", author=user)

    response = _login(user).post(
        MERGE_URL,
        {
            "source": "Merge Conflict Source",
            "destination": "Merge Conflict Destination",
            "cutoff_revid": str(revisions[1].pk),
            "base_revid": str(stale),
        },
    )

    assert response.status_code == 409
    assert "changed since base_revid" in response.content.decode()
    source.refresh_from_db()
    assert source.is_deleted is False
    assert source.revisions.count() == 3


def test_merge_history_post_is_csrf_protected(user):
    """The merge write rejects a POST without a CSRF token."""
    source, revisions = _page_with_revisions("Merge CSRF Source", ["one", "two", "current"], user)
    destination = make_page(title="Merge CSRF Destination", main="dest", author=user)

    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    response = client.post(
        MERGE_URL,
        {
            "source": "Merge CSRF Source",
            "destination": "Merge CSRF Destination",
            "cutoff_revid": str(revisions[1].pk),
            "base_revid": str(destination.current_revision_id),
        },
    )

    assert response.status_code == 403
    source.refresh_from_db()
    assert source.is_deleted is False


def test_compare_pages_renders_both_sides(user):
    """Two page titles produce an aligned old/new table."""
    make_page(title="Compare Alpha", main="alpha line", author=user)
    make_page(title="Compare Beta", main="beta line", author=user)

    response = _login(_reader("tool-compare-reader")).get(
        COMPARE_URL, {"page1": "Compare Alpha", "page2": "Compare Beta"}
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "alpha line" in body
    assert "beta line" in body
    assert "Compare Alpha" in body
    assert "Compare Beta" in body


def test_compare_pages_accepts_revision_ids(user):
    """Explicit revids select older revisions instead of the current ones."""
    page = make_page(title="Compare Revision", main="first text", author=user)
    first_revid = page.current_revision_id
    second = make_revision(page, main="second text", author=user)
    page.refresh_from_db()

    response = _login(user).get(
        COMPARE_URL,
        {"rev1": str(first_revid), "rev2": str(second.pk)},
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "first text" in body
    assert "second text" in body


def test_compare_pages_hides_suppressed_revisions_from_readers(user):
    """A suppressed revision is unavailable unless the caller may review it."""
    page = make_page(title="Compare Suppressed", main="hidden text", author=user)
    current = page.current_revision
    assert current is not None
    Revision.objects.filter(pk=current.pk).update(suppressed=True)

    response = _login(_reader("tool-compare-suppressed")).get(
        COMPARE_URL, {"page1": "Compare Suppressed", "page2": "Compare Suppressed"}
    )

    assert response.status_code == 404
    body = response.content.decode()
    assert "not available" in body or "No page has that title." in body


def test_compare_pages_requires_read():
    """Anonymous comparison is forbidden when anonymous read is disabled."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(COMPARE_URL, {"page1": "A", "page2": "B"})

    assert response.status_code == 403


def test_expand_templates_expands_without_saving(user):
    """A submitted invocation expands using the stored template and writes nothing."""
    template = make_page(
        title="Greet",
        main="Hello {{{1|world}}}",
        namespace=TEMPLATE,
        author=user,
    )

    response = _login(_reader("tool-expand-reader")).post(
        EXPAND_URL, {"text": "{{Greet|there}}", "title": "Expansion test"}
    )

    assert response.status_code == 200
    body = response.content.decode()
    assert "Hello there" in body
    assert template.revisions.count() == 1


def test_expand_templates_rejects_oversized_input(user):
    """The input cap is enforced before expansion starts."""
    response = _login(user).post(EXPAND_URL, {"text": "x" * 200_001})

    assert response.status_code == 400
    assert "expansion limit" in response.content.decode()


def test_expand_templates_requires_read():
    """Anonymous expansion is forbidden when anonymous read is disabled."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(EXPAND_URL)

    assert response.status_code == 403


def test_purge_rerenders_and_reports_no_cache(user):
    """A POST rebuilds the page and states that there is no persistent cache."""
    page = make_page(title="Purge UI Page", main="purge body", author=user)
    revision_count = page.revisions.count()

    response = _login(user).post(PURGE_URL, {"title": "Purge UI Page"})

    assert response.status_code == 200
    body = response.content.decode()
    assert "Purge UI Page" in body
    assert "does not keep a persistent page render cache" in body
    page.refresh_from_db()
    assert page.revisions.count() == revision_count


def test_purge_get_shows_the_form(user):
    """A GET renders the page-selection form."""
    response = _login(user).get(PURGE_URL)

    assert response.status_code == 200
    assert 'name="title"' in response.content.decode()


def test_purge_missing_page_is_404(user):
    """An unknown title reports a clear 404."""
    response = _login(user).post(PURGE_URL, {"title": "No Such Purge Page"})

    assert response.status_code == 404
    assert "No page has that title." in response.content.decode()


def test_purge_requires_read():
    """Anonymous purge is forbidden when anonymous read is disabled."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().post(PURGE_URL, {"title": "Main Page"})

    assert response.status_code == 403


def test_api_help_lists_declared_modules_and_docs_link(user):
    """The page derives actions and query modules from the adapter sets."""
    response = _login(_reader("tool-api-reader")).get(API_HELP_URL)

    assert response.status_code == 200
    body = response.content.decode()
    assert reverse("api-docs") in body
    assert "<code>query</code>" in body
    assert "<code>edit</code>" in body
    assert "<code>siteinfo</code>" in body
    assert "<code>recentchanges</code>" in body


def test_api_help_requires_read():
    """Anonymous API help is forbidden when anonymous read is disabled."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(API_HELP_URL)

    assert response.status_code == 403
