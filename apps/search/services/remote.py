"""Rust search-v1 client, outbox sink and full rebuild.

The Django database projection remains the default query path. When
``DJANKI_SEARCH_SERVICE_URL`` is set and the outbox sink below is configured
(``DJANKI_OUTBOX_SINK=apps.search.services.remote.push_event``), the user
search paths (REST, web UI, MediaWiki ``list=search``) and the internal search
endpoint query the Rust service, falling back to the database projection when
the service is unreachable; the sink keeps its index in step with current
pages. Index documents carry the page namespace and follow the database
projection's semantics: code-model pages contribute their title only.
"""

from __future__ import annotations

import json
from urllib import error, parse, request

from django.conf import settings

from apps.core.constants import CODE_CONTENT_MODELS, ContentModel, SlotRole
from apps.core.exceptions import SearchServiceError
from apps.core.models.page import Page
from apps.core.namespaces import MEDIAWIKI
from apps.core.services.content import canonicalize
from apps.core.services.events import PAGE_DELETED
from apps.core.services.revisions import get_revision_state
from common.utils import internal_urlopen

SEARCH_CONTRACT = "search/1"
"""Contract header the Rust service must return."""


class RemoteSearchClient:
    """HTTP client for the Rust search-v1 service."""

    def __init__(self, base_url: str, *, token: str = "", timeout: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def reset(self) -> None:
        """Clear the remote index."""
        self._request("POST", "/internal/v1/index/reset")

    def index_document(self, payload: dict) -> int:
        """Upsert one document and return its page id."""
        response = self._request("POST", "/internal/v1/index", payload)
        page_id = response.get("page_id")
        if not isinstance(page_id, int):
            raise SearchServiceError("Search service returned a non-integer page_id")
        return page_id

    def remove(self, page_id: int) -> None:
        """Remove one document."""
        self._request("DELETE", f"/internal/v1/index/{page_id}")

    def search(
        self,
        query: str,
        *,
        limit: int = 20,
        offset: int = 0,
        namespaces: list[int] | None = None,
    ) -> list[dict]:
        """Return search-v1 hits, optionally limited to ``namespaces``.

        The namespace filter is sent as the additive ``namespace`` parameter;
        older services ignore it, so callers re-apply it against the database.
        """
        params: dict[str, object] = {"q": query, "limit": limit, "offset": offset}
        if namespaces is not None:
            params["namespace"] = ",".join(str(namespace) for namespace in namespaces)
        parameters = parse.urlencode(params)
        response = self._request(
            "GET",
            f"/internal/v1/search?{parameters}",
            expected_contract=SEARCH_CONTRACT,
        )
        results = response.get("results")
        if not isinstance(results, list):
            raise SearchServiceError("Search service returned a non-list results field")
        return results

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        expected_contract: str | None = None,
    ) -> dict:
        body = None
        headers = {}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["X-Djanki-Internal-Token"] = self.token
        http_request = request.Request(
            f"{self.base_url}{path}",
            data=body,
            method=method,
            headers=headers,
        )
        try:
            with internal_urlopen(http_request, timeout=self.timeout) as response:
                contract = response.headers.get("X-Djanki-Contract")
                raw = response.read()
        except error.HTTPError as exc:
            raise SearchServiceError(f"Search service returned HTTP {exc.code}") from exc
        except (error.URLError, TimeoutError) as exc:
            raise SearchServiceError(f"Search service is unavailable: {exc}") from exc
        if expected_contract is not None and contract != expected_contract:
            raise SearchServiceError(
                f"Search service contract {contract!r} does not match {expected_contract!r}"
            )
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SearchServiceError("Search service returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise SearchServiceError("Search service returned a non-object response")
        return data


REMOTE_SINK = "apps.search.services.remote.push_event"
"""Outbox sink value that keeps the remote index maintained."""


def remote_search_configured() -> bool:
    """Return whether user search should query the Rust service.

    Both halves are required: a service URL and the outbox sink that keeps
    its index in step. A URL alone would query an unmaintained index, so the
    database projection stays authoritative (the internal endpoint applies
    the same gate).
    """
    return get_client() is not None and getattr(settings, "DJANKI_OUTBOX_SINK", "") == REMOTE_SINK


def get_client() -> RemoteSearchClient | None:
    """Return a client when ``DJANKI_SEARCH_SERVICE_URL`` is configured."""
    url = getattr(settings, "DJANKI_SEARCH_SERVICE_URL", "")
    if not url:
        return None
    return RemoteSearchClient(url, token=getattr(settings, "DJANKI_INTERNAL_TOKEN", ""))


def document_payload(page: Page) -> dict | None:
    """Build the index document for a page's visible current revision.

    The document mirrors the database projection (``sync_search_document``):
    it carries the page ``namespace`` for namespace filtering, and a
    code-model (CSS/JS/JSON) page contributes its title only — no source text
    and no properties — so code never surfaces as prose in remote results.
    """
    revision = page.current_revision
    if (
        revision is None
        or page.is_deleted
        or page.is_suppressed
        or revision.suppressed
        or page.namespace == MEDIAWIKI
    ):
        return None
    state = get_revision_state(revision)
    properties = state[SlotRole.PROPERTIES].as_json()
    titles = properties.get("titles")
    title = titles.get("primary") if isinstance(titles, dict) else ""
    if not isinstance(title, str):
        title = ""
    main_slot = state[SlotRole.MAIN]
    if main_slot.content_model in CODE_CONTENT_MODELS:
        text = ""
        properties_text = "{}"
    else:
        text = main_slot.text
        properties_text = canonicalize(properties, ContentModel.JSON)
    return {
        "page_id": page.pk,
        "revision_id": revision.pk,
        "namespace": page.namespace,
        "title": title,
        "text": text,
        "properties": properties_text,
    }


def push_page(page_id: int) -> None:
    """Push a page's current state, or remove it when it is not visible."""
    client = get_client()
    if client is None:
        return
    page = Page.objects.select_related("current_revision").filter(pk=page_id).first()
    payload = document_payload(page) if page is not None else None
    if payload is None:
        client.remove(page_id)
    else:
        client.index_document(payload)


def push_event(envelope: dict) -> None:
    """Outbox sink: keep the remote index in step with page and revision events."""
    data = envelope.get("data")
    if not isinstance(data, dict):
        return
    page_id = data.get("page_id")
    if not isinstance(page_id, int):
        return
    if envelope.get("type") == PAGE_DELETED:
        client = get_client()
        if client is not None:
            client.remove(page_id)
        return
    push_page(page_id)


def rebuild_remote_search_index() -> int:
    """Reset the remote index and push every visible current page."""
    client = get_client()
    if client is None:
        return 0
    client.reset()
    pushed = 0
    pages = (
        Page.objects.filter(is_deleted=False, is_suppressed=False)
        .exclude(current_revision__isnull=True)
        .exclude(namespace=MEDIAWIKI)
        .select_related("current_revision")
        .order_by("pk")
    )
    for page in pages.iterator():
        payload = document_payload(page)
        if payload is None:
            continue
        client.index_document(payload)
        pushed += 1
    return pushed


__all__ = [
    "REMOTE_SINK",
    "RemoteSearchClient",
    "document_payload",
    "get_client",
    "remote_search_configured",
    "push_event",
    "push_page",
    "rebuild_remote_search_index",
]
