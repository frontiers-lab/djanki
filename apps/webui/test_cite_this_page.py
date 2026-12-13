"""Browser coverage for ``Special:CiteThisPage`` (ADR 0053)."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.urls import reverse

from apps.core.models.site import SiteConfig
from apps.core.services.pages import delete_page
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db
CITE_URL = "/special/cite-this-page/"


def _login(user):
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "cite-reader"):
    """Return an account that may read the wiki but has no special rights."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def test_cite_this_page_shows_text_markup_and_permalink(user):
    """The page renders plain text, wiki markup and a revision permalink."""
    page = make_page(title="Cite Page", main="Content", author=user)
    revid = page.current_revision_id
    permalink = reverse("wiki-revision", kwargs={"lookup": revid})

    response = _login(user).get(CITE_URL, {"title": "Cite Page"})

    assert response.status_code == 200
    body = response.content.decode()
    assert "Cite Page" in body
    assert "[[Cite Page]]" in body
    assert str(revid) in body
    assert permalink in body
    assert SiteConfig.get_solo().site_name in body

    by_page_param = _login(user).get(CITE_URL, {"page": "Cite Page"})
    assert by_page_param.status_code == 200
    assert "[[Cite Page]]" in by_page_param.content.decode()


def test_cite_this_page_accepts_oldid_for_the_permalink(user):
    """``id`` selects an old revision and cites that permalink."""
    page = make_page(title="Cite Oldid", main="First", author=user)
    first_revid = page.current_revision_id
    second = make_revision(page, main="Second")
    assert first_revid is not None
    assert second.pk != first_revid

    response = _login(user).get(CITE_URL, {"title": "Cite Oldid", "id": str(first_revid)})

    assert response.status_code == 200
    body = response.content.decode()
    assert reverse("wiki-revision", kwargs={"lookup": first_revid}) in body
    assert reverse("wiki-revision", kwargs={"lookup": second.pk}) not in body
    assert f"revision {first_revid}" in body


def test_cite_this_page_escapes_site_name(user):
    """The site name is escaped in every snippet."""
    config = SiteConfig.get_solo()
    config.site_name = "<script>alert(1)</script>"
    config.save()
    make_page(title="Cite Escaped", main="Content", author=user)

    response = _login(user).get(CITE_URL, {"title": "Cite Escaped"})

    assert response.status_code == 200
    body = response.content.decode()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body


def test_cite_this_page_missing_page_is_clear_404(user):
    """An unknown title renders a clear error with status 404."""
    response = _login(user).get(CITE_URL, {"title": "No Such Cite Page"})

    assert response.status_code == 404
    assert "No page has that title." in response.content.decode()


def test_cite_this_page_deleted_page_is_404(user):
    """A soft-deleted page has no citation output."""
    page = make_page(title="Cite Deleted", main="Content", author=user)
    base_revid = page.current_revision_id
    assert base_revid is not None
    delete_page(
        page_id=page.pk,
        author=user,
        base_revid=base_revid,
    )

    response = _login(user).get(CITE_URL, {"title": "Cite Deleted"})

    assert response.status_code == 404
    assert "No page has that title." in response.content.decode()


def test_cite_this_page_hides_suppressed_page_from_readers(user):
    """Suppressed pages are 404 for readers and visible to reviewers."""
    page = make_page(title="Cite Hidden", main="Content", author=user)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])

    reader_response = _login(_reader()).get(CITE_URL, {"title": "Cite Hidden"})
    assert reader_response.status_code == 404
    assert "No page has that title." in reader_response.content.decode()

    reviewer_response = _login(user).get(CITE_URL, {"title": "Cite Hidden"})
    assert reviewer_response.status_code == 200
    assert "[[Cite Hidden]]" in reviewer_response.content.decode()


def test_cite_this_page_requires_read(user):
    """Anonymous readers are forbidden when anonymous read is disabled."""
    config = SiteConfig.get_solo()
    config.anonymous_read = False
    config.save()

    response = Client().get(CITE_URL, {"title": "Cite Page"})

    assert response.status_code == 403


def test_special_index_links_cite_this_page(user):
    """The Tools section links the new special page for readers."""
    body = _login(_reader("cite-index-reader")).get(reverse("wiki-special-index")).content.decode()

    assert CITE_URL in body
