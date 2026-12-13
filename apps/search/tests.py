"""Tests for the current-revision search projection and the v1 contract."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.core.exceptions import PermissionDenied
from apps.core.namespaces import HELP, MAIN, TEMPLATE
from apps.core.services.pages import create_page, edit_page
from apps.search.backends import DatabaseSearchBackend
from apps.search.conformance import (
    CONTRACT_VERSION,
    DEFAULT_LIMIT,
    IndexDocument,
    SearchHit,
    assert_search_conformance,
    check_search_conformance,
    load_search_contract,
)
from apps.search.models import SearchDocument
from apps.search.services.index import (
    rebuild_search_index,
    search_documents,
    search_suggestions,
)

pytestmark = pytest.mark.django_db


def test_search_projection_updates_with_revisions_and_rebuilds(user):
    """Search results follow new content and the rebuild check finds no drift."""
    page = create_page(
        title="Search target",
        main_content="A lighthouse stands by the coast",
        author=user,
        properties={
            "schema": 1,
            "titles": {"primary": "Search target", "aliases": []},
            "categories": [],
            "infobox": {"location": "Coast"},
        },
    ).value

    document = SearchDocument.objects.get(page=page)
    assert document.source_revision_id == page.current_revision_id
    assert search_documents(query="lighthouse", user=user).get().page_id == page.pk

    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        main="A mountain rises inland",
    )

    assert not search_documents(query="lighthouse", user=user).exists()
    assert search_documents(query="mountain", user=user).get().page_id == page.pk
    assert rebuild_search_index(check_only=True) == 0


def test_search_api_returns_page_hits(api_client, user):
    """Search API includes page, revision and snippet metadata."""
    create_page(
        title="API search",
        main_content="The searchable phrase lives here",
        author=user,
    )

    response = api_client.get("/api/v1/search/", {"q": "searchable phrase"})

    assert response.status_code == 200
    assert response.data["results"][0]["title"] == "API search"
    assert "searchable phrase" in response.data["results"][0]["snippet"]


def test_search_requires_read_permission(plain_user):
    """Search does not expose indexed content without the site's read right."""
    with pytest.raises(PermissionDenied):
        search_documents(query="anything", user=plain_user)


def test_search_documents_filters_by_namespace(user):
    """The namespace filter narrows hits without relaxing visibility rules."""
    main = create_page(
        title="Namespace main target",
        main_content="shared namespace token",
        author=user,
    ).value
    template = create_page(
        title="Template:Namespace template target",
        main_content="shared namespace token",
        author=user,
    ).value

    everybody = search_documents(query="shared namespace token", user=user)
    assert {document.page_id for document in everybody} == {main.pk, template.pk}

    main_only = search_documents(query="shared namespace token", user=user, namespaces=[MAIN])
    assert [document.page_id for document in main_only] == [main.pk]

    template_only = search_documents(
        query="shared namespace token", user=user, namespaces=[TEMPLATE]
    )
    assert [document.page_id for document in template_only] == [template.pk]

    assert not search_documents(
        query="shared namespace token", user=user, namespaces=[HELP]
    ).exists()


def test_search_suggestions_match_misspelled_titles(user):
    """Did-you-mean suggestions match close titles case-insensitively."""
    create_page(
        title="Lighthouse keeper",
        main_content="A title page",
        author=user,
    )

    suggestions = search_suggestions("Lighthous keeper", user)

    assert [suggestion.title for suggestion in suggestions] == ["Lighthouse keeper"]


def test_search_suggestions_skip_hidden_pages(user):
    """Suppressed pages never appear in did-you-mean suggestions."""
    page = create_page(
        title="Hidden Lighthouse",
        main_content="Hidden content",
        author=user,
    ).value
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])

    assert search_suggestions("Hidden Lighthous", user) == []


def test_search_suggestions_return_nothing_without_a_close_match(user):
    """A query with no close title yields an empty suggestion list."""
    create_page(title="Coast", main_content="A lighthouse stands here", author=user)

    assert search_suggestions("zzzzzzzzzz", user) == []


def test_search_suggestions_require_read_permission(plain_user):
    """Suggestions expose titles and therefore require the read right."""
    with pytest.raises(PermissionDenied):
        search_suggestions("anything", plain_user)


def test_title_matches_rank_before_body_matches(user):
    """A title hit outranks an older body hit even when the body page is newer."""
    title_hit = create_page(
        title="Lighthouse keeper",
        main_content="A title page",
        author=user,
    ).value
    create_page(
        title="Coast",
        main_content="A lighthouse stands by the coast",
        author=user,
    )

    results = list(search_documents(query="lighthouse", user=user))

    assert results[0].page_id == title_hit.pk


def test_results_within_a_tier_are_newest_first(user):
    """Body-only matches keep the newest-first tie-break."""
    older = create_page(title="Older", main_content="Shared phrase here", author=user).value
    newer = create_page(title="Newer", main_content="Shared phrase here", author=user).value
    SearchDocument.objects.filter(page=older).update(updated_at=timezone.now() - timedelta(days=1))
    SearchDocument.objects.filter(page=newer).update(updated_at=timezone.now())

    results = list(search_documents(query="shared phrase", user=user))

    assert [document.page_id for document in results] == [newer.pk, older.pk]


class InMemorySearchBackend:
    """A second implementation used to prove the contract is engine-neutral.

    It keeps documents in a dictionary and matches substrings directly, sharing
    no code with the database projection.
    """

    def __init__(self) -> None:
        self._documents: dict[int, tuple[IndexDocument, int]] = {}
        self._next_id = 1

    def reset(self) -> None:
        """Forget every indexed document."""
        self._documents.clear()
        self._next_id = 1

    def index(self, document: IndexDocument) -> int:
        """Store one document and return its page id."""
        page_id = self._next_id
        self._next_id += 1
        self._documents[page_id] = (document, page_id * 100)
        return page_id

    def search(self, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0) -> list[SearchHit]:
        """Return documents whose title, text or properties contain ``query``."""
        needle = query.casefold()
        if not needle:
            return []
        hits: list[SearchHit] = []
        for page_id, (document, revision_id) in sorted(self._documents.items()):
            haystack = "\n".join(
                [
                    document.title,
                    document.text,
                    json.dumps(document.properties, ensure_ascii=False, sort_keys=True),
                ]
            )
            if needle in haystack.casefold():
                hits.append(
                    SearchHit(
                        page_id=page_id,
                        revision_id=revision_id,
                        title=document.title,
                        snippet=haystack,
                    )
                )
        return hits[offset : offset + limit]


class EmptySearchBackend:
    """An implementation that satisfies the protocol but never matches."""

    def reset(self) -> None:
        """Nothing to reset."""

    def index(self, document: IndexDocument) -> int:
        """Accept a document without storing it."""
        return 1

    def search(self, query: str, *, limit: int = DEFAULT_LIMIT, offset: int = 0) -> list[SearchHit]:
        """Return no hits for every query."""
        return []


def test_contract_declares_version_corpus_and_unique_cases():
    """The checked-in contract has the expected version and well-formed cases."""
    contract = load_search_contract()
    assert CONTRACT_VERSION == 1
    assert len(contract.corpus) >= 3
    assert len(contract.cases) >= 6
    names = [case.name for case in contract.cases]
    assert len(names) == len(set(names))
    keys = [entry.key for entry in contract.corpus]
    assert len(keys) == len(set(keys))


def test_database_backend_passes_the_v1_search_contract(user):
    """The database projection is the reference implementation of contract v1."""
    backend = DatabaseSearchBackend(user)
    try:
        assert check_search_conformance(backend) == []
        assert_search_conformance(backend)
    finally:
        backend.reset()


def test_contract_is_engine_neutral():
    """A different in-memory implementation passes the same conformance suite."""
    assert check_search_conformance(InMemorySearchBackend()) == []


def test_conformance_suite_rejects_a_nonconforming_backend():
    """The suite is not vacuous: an always-empty backend fails."""
    failures = check_search_conformance(EmptySearchBackend())
    assert failures
    with pytest.raises(AssertionError, match="search conformance failures"):
        assert_search_conformance(EmptySearchBackend())
