"""Search-document projection and query services."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import get_close_matches

from django.conf import settings
from django.db import transaction
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.utils import timezone

from apps.core.constants import CODE_CONTENT_MODELS, SlotRole
from apps.core.exceptions import ContentValidationError, PermissionDenied, SearchServiceError
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.namespaces import MEDIAWIKI
from apps.core.permissions import can
from apps.core.services.revisions import get_revision_state
from apps.search.models import SearchDocument
from common.hooks import apply_filters

logger = logging.getLogger(__name__)

REMOTE_SEARCH_MAX_LIMIT = 100
"""Largest page the search-v1 contract returns in one remote query."""

SUGGESTION_SCAN_LIMIT = 2000
"""Fallback maximum rows read by each bounded query behind did-you-mean suggestions.

The effective value comes from ``settings.DJANKI_SEARCH_SUGGEST_SCAN_LIMIT``;
this constant is only used when the setting is absent (for example in a bare
Django configuration that does not load ``config.settings``).
"""

SUGGESTION_CUTOFF = 0.6
"""Minimum :func:`difflib.get_close_matches` similarity for a suggestion."""

SUGGESTION_HARD_MAX_SCAN_LIMIT = 100_000
"""Safety ceiling for an operator-supplied scan limit (one bounded query)."""

OPENSEARCH_DEFAULT_LIMIT = 10
"""Default number of titles returned by :func:`search_opensearch`."""

OPENSEARCH_MAX_LIMIT = 20
"""Largest number of titles MediaWiki's ``action=opensearch`` returns."""


@dataclass(frozen=True)
class SearchSuggestion:
    """One close title match for a possibly misspelled query."""

    page_id: int
    title: str
    namespace: int


@dataclass(frozen=True)
class OpenSearchHit:
    """One readable title match for the MediaWiki opensearch response."""

    page_id: int
    title: str
    namespace: int
    description: str


def _visible_documents(user: object) -> QuerySet[SearchDocument]:
    """Return projection rows the reader may see, before query matching.

    Raises:
        PermissionDenied: If ``user`` does not hold the site read right.
    """
    if not can(user, "read"):
        raise PermissionDenied("You may not search this wiki")
    return (
        SearchDocument.objects.select_related("page", "source_revision")
        .exclude(page__namespace=MEDIAWIKI)
        .filter(page__is_deleted=False, page__is_suppressed=False)
        .filter(page__current_revision__suppressed=False, page__current_revision__deleted=False)
    )


def _primary_title(properties: dict[str, object]) -> str:
    """Return the validated primary page title from revision properties."""
    titles = properties.get("titles")
    if not isinstance(titles, dict) or not isinstance(titles.get("primary"), str):
        raise ContentValidationError("Properties must contain a primary title")
    return titles["primary"]


def _search_text_fields(
    title: str,
    main_text: str,
    properties_text: str,
    content_model: str,
) -> tuple[str, str]:
    """Return ``(searchable_text, snippet_text)`` for one revision.

    Code pages keep their title searchable but contribute no prose body or
    snippet: CSS, JavaScript and JSON are data, and indexing source lines as
    article text would pollute full-text results and excerpts.
    """
    if content_model in CODE_CONTENT_MODELS:
        return title, ""
    return f"{title}\n{main_text}\n{properties_text}", main_text


def sync_search_document(
    *,
    page: Page,
    revision: Revision,
    properties: dict[str, object],
) -> None:
    """Update a page's searchable snapshot within the revision transaction."""
    if page.namespace == MEDIAWIKI or page.is_suppressed or revision.suppressed or revision.deleted:
        # Interface messages are configuration, not content, and a suppressed
        # page or revision is invisible everywhere else. Remove any stale row too.
        SearchDocument.objects.filter(page=page).delete()
        return
    state = get_revision_state(revision)
    main_slot = state[SlotRole.MAIN]
    title = _primary_title(properties)
    properties_text = json.dumps(properties, ensure_ascii=False, sort_keys=True)
    searchable_text, snippet_text = _search_text_fields(
        title,
        main_slot.text,
        properties_text,
        main_slot.content_model,
    )
    SearchDocument.objects.update_or_create(
        page=page,
        defaults={
            "source_revision": revision,
            "title": title,
            "searchable_text": searchable_text,
            "snippet_text": snippet_text,
            "updated_at": timezone.now(),
        },
    )


def search_documents(
    *,
    query: str,
    user: object,
    namespaces: Iterable[int] | None = None,
) -> QuerySet[SearchDocument]:
    """Return visible indexed pages matching a case-insensitive substring query.

    Title matches rank before text and property matches; within a tier results are
    newest first. Ordering is not part of the search-v1 contract. ``namespaces``
    optionally limits matches to those namespace ids and is applied before ranking;
    it never relaxes the visibility or read-permission rules. ``None`` means every
    searchable namespace, while an empty iterable matches nothing.
    """
    normalized_query = query.strip()
    if not normalized_query:
        return SearchDocument.objects.none()
    documents = _visible_documents(user)
    normalized_query = str(apply_filters("search.query", normalized_query, user=user)).strip()
    if not normalized_query:
        return SearchDocument.objects.none()
    if namespaces is not None:
        documents = documents.filter(page__namespace__in=list(namespaces))
    return documents.filter(
        Q(title__icontains=normalized_query) | Q(searchable_text__icontains=normalized_query)
    ).order_by(
        Case(
            When(title__icontains=normalized_query, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
        "-updated_at",
        "page_id",
    )


def remote_search_documents(
    *,
    query: str,
    user: object,
    namespaces: Iterable[int] | None = None,
    limit: int = REMOTE_SEARCH_MAX_LIMIT,
    offset: int = 0,
) -> list[SearchDocument] | None:
    """Return Rust-service hits as visible ``SearchDocument`` rows, or ``None``.

    ``None`` means the caller must use the database path
    (:func:`search_documents`): the remote service is not configured as the
    maintained index (see ``remote_search_configured``) or it failed, in
    which case the database projection is the fallback rather than an error
    page. A configured service that answers returns a list (possibly empty).

    Read permission and the ``search.query`` filter apply exactly as on the
    database path. Remote hits are re-checked against database visibility
    and the namespace filter, so a stale index cannot leak a deleted,
    suppressed or out-of-namespace page; row metadata (title, revision,
    update time) comes from the database, while the excerpt is the remote
    snippet cleaned to plain text like :func:`search_snippet` output.
    ``limit`` is clamped to the contract maximum of 100.
    """
    from apps.search.services.remote import get_client, remote_search_configured

    if not remote_search_configured():
        return None
    normalized_query = query.strip()
    if not normalized_query:
        return []
    # Raises PermissionDenied for readers without the site read right, and
    # gives the visibility queryset used to re-check remote hits below.
    visible = _visible_documents(user)
    normalized_query = str(apply_filters("search.query", normalized_query, user=user)).strip()
    if not normalized_query:
        return []
    namespace_list = list(namespaces) if namespaces is not None else None
    if namespace_list is not None and not namespace_list:
        return []
    client = get_client()
    if client is None:  # pragma: no cover - remote_search_configured checked
        return None
    try:
        hits = client.search(
            normalized_query,
            limit=max(1, min(limit, REMOTE_SEARCH_MAX_LIMIT)),
            offset=max(0, offset),
            namespaces=namespace_list,
        )
    except SearchServiceError:
        logger.warning("Remote search failed; falling back to the database", exc_info=True)
        return None
    snippets: dict[int, str] = {}
    ordered_ids: list[int] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        page_id = hit.get("page_id")
        if not isinstance(page_id, int) or page_id in snippets:
            continue
        snippet = hit.get("snippet")
        snippets[page_id] = plain_snippet_text(snippet) if isinstance(snippet, str) else ""
        ordered_ids.append(page_id)
    documents = visible.filter(page_id__in=ordered_ids)
    if namespace_list is not None:
        documents = documents.filter(page__namespace__in=namespace_list)
    by_page_id = {document.page_id: document for document in documents}
    results: list[SearchDocument] = []
    for page_id in ordered_ids:
        document = by_page_id.get(page_id)
        if document is None:
            continue
        if snippets[page_id]:
            # In-memory only: search_snippet() then excerpts the remote text.
            document.snippet_text = snippets[page_id]
        results.append(document)
    return results


def _suggestion_scan_limit() -> int:
    """Return the configured per-query candidate scan size.

    The setting is read at call time so tests and operators can tune recall
    without reloading the module. Non-integer, non-positive or absurd values fall
    back to :data:`SUGGESTION_SCAN_LIMIT` and the hard ceiling so a typo cannot
    turn the suggestion path into an unbounded table scan.
    """
    raw = getattr(settings, "DJANKI_SEARCH_SUGGEST_SCAN_LIMIT", SUGGESTION_SCAN_LIMIT)
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        return SUGGESTION_SCAN_LIMIT
    if limit <= 0:
        return SUGGESTION_SCAN_LIMIT
    return min(limit, SUGGESTION_HARD_MAX_SCAN_LIMIT)


def search_suggestions(
    query: str,
    user: object,
    limit: int = 5,
    namespaces: Iterable[int] | None = None,
) -> list[SearchSuggestion]:
    """Return close title matches for a possibly misspelled query.

    Matching is case-insensitive and uses :func:`difflib.get_close_matches` over
    visible indexed titles. Candidates come from exactly two bounded queries:
    a fallback prefix scan ordered by title (titles beginning with the query's
    first character) and a recent-titles window ordered by update time. The
    title-ordered scan is deliberately independent of recency: it recalls a
    correct title that many newer pages would otherwise push out of an
    update-time-only window. Each query reads at most
    ``settings.DJANKI_SEARCH_SUGGEST_SCAN_LIMIT`` rows (default 2000), so the
    whole table is never materialized and the cost is at most two SQL queries
    and ``2 * scan_limit`` candidate rows, with no per-candidate permission
    lookup.

    The candidate queryset applies the same read and visibility predicates as
    :func:`search_documents`, so hidden and unreadable pages never surface.
    At most ``limit`` suggestions are returned.

    Raises:
        PermissionDenied: If ``user`` does not hold the site read right.
    """
    normalized_query = query.strip()
    if not normalized_query or limit <= 0:
        return []
    scan_limit = _suggestion_scan_limit()
    documents = _visible_documents(user)
    if namespaces is not None:
        documents = documents.filter(page__namespace__in=list(namespaces))
    candidate_queries = (
        documents.filter(title__istartswith=normalized_query[:1]).order_by("title", "page_id"),
        documents.order_by("-updated_at", "page_id"),
    )
    candidates: dict[str, SearchSuggestion] = {}
    for queryset in candidate_queries:
        rows = queryset.values_list("page_id", "title", "page__namespace")[:scan_limit]
        for page_id, title, namespace in rows:
            candidates.setdefault(
                title.casefold(),
                SearchSuggestion(page_id=page_id, title=title, namespace=namespace),
            )
    matches = get_close_matches(
        normalized_query.casefold(),
        list(candidates),
        n=limit,
        cutoff=SUGGESTION_CUTOFF,
    )
    return [candidates[match] for match in matches]


def search_opensearch(
    *,
    query: str,
    user: object,
    limit: int = OPENSEARCH_DEFAULT_LIMIT,
    namespaces: Iterable[int] | None = None,
) -> list[OpenSearchHit]:
    """Return readable title matches for MediaWiki ``action=opensearch``.

    Matching is a case-insensitive substring over the visible search index's
    primary titles, so it accepts both a prefix and a word in the middle of a
    title. Prefix matches rank first and the rest follow title order, giving a
    deterministic result independent of update time. ``namespaces`` optionally
    limits hits to those namespace ids and never relaxes read or visibility
    rules; ``None`` means every searchable namespace. Rows are de-duplicated by
    ``(namespace, case-folded title)`` and capped at ``limit``.

    The description is a plain-text excerpt only when the query actually occurs
    in the page body; a title-only match gets an empty description so the caller
    can render the title by itself.

    Raises:
        PermissionDenied: If ``user`` does not hold the site read right.
    """
    normalized_query = query.strip()
    if not normalized_query or limit <= 0:
        return []
    documents = _visible_documents(user)
    if namespaces is not None:
        documents = documents.filter(page__namespace__in=list(namespaces))
    candidates = documents.filter(title__icontains=normalized_query).order_by(
        Case(
            When(title__istartswith=normalized_query, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
        "title",
        "page_id",
    )[: limit * 4]
    hits: list[OpenSearchHit] = []
    seen: set[tuple[int, str]] = set()
    for document in candidates:
        key = (document.page.namespace, document.title.casefold())
        if key in seen:
            continue
        seen.add(key)
        description = ""
        if normalized_query.casefold() in (document.snippet_text or "").casefold():
            description = search_snippet(document, normalized_query, radius=40)
        hits.append(
            OpenSearchHit(
                page_id=document.page_id,
                title=document.title,
                namespace=document.page.namespace,
                description=description,
            )
        )
        if len(hits) >= limit:
            break
    return hits


_SNIPPET_LINK_RE = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_SNIPPET_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_SNIPPET_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+")
_SNIPPET_WIKI_HEADING_RE = re.compile(r"(?m)^={1,6}\s*(.*?)\s*={1,6}$")
_SNIPPET_TABLE_RULE_RE = re.compile(r"(?m)^\|?[\s:|-]+\|?$")
_SNIPPET_MARKUP_RE = re.compile(r"(\*\*|__|~~|`+)")


def plain_snippet_text(text: str) -> str:
    """Strip Markdown/wikitext syntax so excerpts read as prose.

    Search results used to show raw source (``## 章节``, ``[[页面]]``, table
    pipes). Cleaning happens at display time in :func:`search_snippet`, so
    existing index rows need no rebuild; the searchable text is untouched.
    """
    text = _SNIPPET_LINK_RE.sub(lambda m: m.group(2) or m.group(1), text)
    text = _SNIPPET_MD_LINK_RE.sub(r"\1", text)
    text = _SNIPPET_HEADING_RE.sub("", text)
    text = _SNIPPET_WIKI_HEADING_RE.sub(r"\1", text)
    text = _SNIPPET_TABLE_RULE_RE.sub(" ", text)
    text = text.replace("|", " ")
    text = _SNIPPET_MARKUP_RE.sub("", text)
    return " ".join(text.split())


def search_snippet(document: SearchDocument, query: str, *, radius: int = 70) -> str:
    """Return a plain-text excerpt around the first query match."""
    text = plain_snippet_text(document.snippet_text or document.title)
    match_at = text.casefold().find(query.casefold())
    if match_at < 0:
        text = (
            document.title
            if query.casefold() in document.title.casefold()
            else plain_snippet_text(document.searchable_text)
        )
        match_at = text.casefold().find(query.casefold())
    if match_at < 0:
        return text[: radius * 2]
    start = max(match_at - radius, 0)
    end = min(match_at + len(query) + radius, len(text))
    prefix = "…" if start else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def rebuild_search_index(*, check_only: bool = False) -> int:
    """Rebuild the search projection or report exact current-state drift."""
    from apps.core.models.page import Page

    pages = (
        Page.objects.exclude(current_revision__isnull=True)
        .exclude(namespace=MEDIAWIKI)
        .filter(
            is_suppressed=False, current_revision__suppressed=False, current_revision__deleted=False
        )
        .select_related("current_revision")
        .order_by("pk")
    )
    old_count = SearchDocument.objects.count()
    if check_only:
        expected = set()
        for page in pages.iterator():
            revision = page.current_revision
            if revision is None:
                continue
            state = get_revision_state(revision)
            properties = state[SlotRole.PROPERTIES].as_json()
            main_slot = state[SlotRole.MAIN]
            title = _primary_title(properties)
            searchable_text, snippet_text = _search_text_fields(
                title,
                main_slot.text,
                json.dumps(properties, ensure_ascii=False, sort_keys=True),
                main_slot.content_model,
            )
            expected.add((page.pk, revision.pk, title, searchable_text, snippet_text))
        actual = set(
            SearchDocument.objects.values_list(
                "page_id",
                "source_revision_id",
                "title",
                "searchable_text",
                "snippet_text",
            )
        )
        return len(expected.symmetric_difference(actual))

    with transaction.atomic():
        SearchDocument.objects.all().delete()
        for page in pages.iterator():
            revision = page.current_revision
            if revision is None:
                continue
            properties = get_revision_state(revision)[SlotRole.PROPERTIES].as_json()
            sync_search_document(page=page, revision=revision, properties=properties)
    return old_count
