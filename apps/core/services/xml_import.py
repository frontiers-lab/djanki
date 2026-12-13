"""Restricted MediaWiki XML import (ADR 0054).

The importer accepts the small, safe subset of the MediaWiki export schema that
Djanki itself writes: a ``<mediawiki>`` root (0.10 or 0.11) containing one or more
``<page>`` elements, each with one or more ``<revision>`` elements. Only the
latest revision (by ``<timestamp>``, falling back to document order) of each page
is imported.

Security posture:

* Input is decoded explicitly as UTF-8 or UTF-16 before parsing, so a byte-level
  check cannot be bypassed with an unusual encoding.
* Any ``<!DOCTYPE`` or ``<!ENTITY`` declaration is rejected before
  :func:`xml.etree.ElementTree.fromstring` runs. This prevents internal entity
  expansion ("billion laughs") and external-entity tricks; Djanki never enables
  external entity resolution.
* The raw document has a hard byte ceiling, the parsed tree has element-count and
  depth ceilings, and each imported text slot has its own byte ceiling.

Titles, content models, timestamps and text are validated per page. A page that
fails validation is reported as an error while the remaining pages in the same
document are still processed, so an operator sees one row per input page.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from xml.etree import ElementTree

from django.contrib.auth import get_user_model

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    DomainError,
    ImportValidationError,
    InvalidTitle,
)
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.permissions import can, can_reuse_current_content, require
from apps.core.services.pages import create_page, edit_page
from apps.core.services.rate_limits import rate_limits_exempt
from apps.core.services.revisions import get_revision_state
from apps.core.titles import normalize_title

MAX_IMPORT_BYTES = 10 * 1024 * 1024
"""Largest accepted XML document, in UTF-8 bytes."""

MAX_IMPORT_ELEMENTS = 200_000
"""Largest accepted parsed element count."""

MAX_IMPORT_DEPTH = 64
"""Largest accepted element nesting depth."""

MAX_IMPORT_PAGES = 1000
"""Largest number of ``<page>`` elements in one document."""

MAX_IMPORT_REVISIONS_PER_PAGE = 5000
"""Largest number of ``<revision>`` elements accepted for one page."""

MAX_IMPORT_TEXT_BYTES = 2 * 1024 * 1024
"""Largest accepted main-slot text, in UTF-8 bytes."""

MAX_IMPORT_COMMENT_CHARS = 255
"""Comment length aligned with ``Revision.comment``'s database column."""

ALLOWED_IMPORT_MODELS = frozenset({ContentModel.WIKITEXT, ContentModel.MARKDOWN, ContentModel.TEXT})
"""Content models an imported main slot may use."""

SUPPORTED_SCHEMA_VERSIONS = frozenset({"0.10", "0.11"})
"""MediaWiki export schema versions accepted by the restricted importer."""

CONFLICT_OVERWRITE = "overwrite"
"""Importing an existing title creates a new revision."""

CONFLICT_NO_OVERWRITE = "no_overwrite"
"""Importing an existing title skips the page."""

CONFLICT_CREATEONLY = "createonly"
"""MediaWiki spelling accepted as an alias for :data:`CONFLICT_NO_OVERWRITE`."""

CONFLICT_CHOICES = (CONFLICT_OVERWRITE, CONFLICT_NO_OVERWRITE)
"""Conflict policies exposed by the browser form and service."""

STATUS_CREATED = "created"
STATUS_UPDATED = "updated"
STATUS_SKIPPED = "skipped"
STATUS_ERROR = "error"
STATUS_WOULD_CREATE = "would_create"
STATUS_WOULD_UPDATE = "would_update"

_DEFAULT_NAMESPACE = 0
_MAX_FREE_TITLE_ATTEMPTS = 1000
_NO_OVERWRITE_ALIASES = frozenset({CONFLICT_NO_OVERWRITE, CONFLICT_CREATEONLY})


@dataclass(frozen=True)
class ParsedRevision:
    """The fields of one ``<revision>`` the importer reads."""

    text: str
    model: str
    comment: str
    timestamp: datetime | None
    contributor_username: str
    contributor_ip: str | None
    order: int


@dataclass(frozen=True)
class _RevisionFailure:
    """A revision that could not be parsed, kept for latest-revision selection."""

    message: str
    timestamp: datetime | None
    order: int


@dataclass(frozen=True)
class ParsedPage:
    """One ``<page>`` element with its selected latest revision or an error."""

    title: str
    namespace: int
    title_key: str | None
    revision: ParsedRevision | None = None
    error: str | None = None


@dataclass(frozen=True)
class ParsedExport:
    """The pages of one safely parsed import document."""

    pages: tuple[ParsedPage, ...]


@dataclass(frozen=True)
class ImportPageResult:
    """The outcome of importing one ``<page>`` element."""

    title: str
    namespace: int
    status: str
    message: str = ""
    page_id: int | None = None
    revision_id: int | None = None


@dataclass(frozen=True)
class ImportResult:
    """The per-page outcome of one import run."""

    dry_run: bool
    conflict: str
    assign_free_titles: bool
    pages: tuple[ImportPageResult, ...]

    @property
    def created_count(self) -> int:
        """Return how many pages were (or would be) created."""
        return sum(1 for page in self.pages if page.status in (STATUS_CREATED, STATUS_WOULD_CREATE))

    @property
    def updated_count(self) -> int:
        """Return how many pages were (or would be) updated."""
        return sum(1 for page in self.pages if page.status in (STATUS_UPDATED, STATUS_WOULD_UPDATE))

    @property
    def skipped_count(self) -> int:
        """Return how many pages were skipped by the conflict policy."""
        return sum(1 for page in self.pages if page.status == STATUS_SKIPPED)

    @property
    def error_count(self) -> int:
        """Return how many pages failed validation or a domain check."""
        return sum(1 for page in self.pages if page.status == STATUS_ERROR)


class _ImportPageError(Exception):
    """Internal per-page failure that is rendered as an error result."""


def _local_name(tag: object) -> str:
    """Return an element's local tag name, ignoring its XML namespace."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _child(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    """Return the first direct child of ``element`` with the given local name."""
    for child in element:
        if _local_name(child.tag) == name:
            return child
    return None


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    """Return every direct child of ``element`` with the given local name."""
    return [child for child in element if _local_name(child.tag) == name]


def _direct_text(element: ElementTree.Element, name: str) -> str | None:
    """Return the stripped text of the first named child, or ``None``."""
    child = _child(element, name)
    if child is None:
        return None
    return (child.text or "").strip()


def _decode_document(data: str | bytes) -> str:
    """Decode, size-check and reject unsafe constructs in an XML document.

    Raises:
        ImportValidationError: If the document is too large, is not UTF-8/UTF-16,
            or contains a ``DOCTYPE`` or ``ENTITY`` declaration.
    """
    if isinstance(data, str):
        text = data
    elif isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        if len(raw) > MAX_IMPORT_BYTES:
            raise ImportValidationError("The XML document exceeds the import size limit")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            try:
                text = raw.decode("utf-16")
            except UnicodeDecodeError as exc:
                raise ImportValidationError("The XML document is not valid UTF-16") from exc
        else:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise ImportValidationError("The XML document must be UTF-8 or UTF-16") from exc
    else:
        raise ImportValidationError("The import document must be bytes or text")

    if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise ImportValidationError("The XML document exceeds the import size limit")
    lowered = text.casefold()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise ImportValidationError(
            "DOCTYPE and ENTITY declarations are not allowed in imported XML"
        )
    return text


def _guard_tree(root: ElementTree.Element) -> None:
    """Reject trees that exceed the element-count or depth ceilings.

    Raises:
        ImportValidationError: If either ceiling is exceeded.
    """
    stack: list[tuple[ElementTree.Element, int]] = [(root, 1)]
    count = 0
    while stack:
        element, depth = stack.pop()
        count += 1
        if count > MAX_IMPORT_ELEMENTS:
            raise ImportValidationError("The XML document contains too many elements")
        if depth > MAX_IMPORT_DEPTH:
            raise ImportValidationError("The XML document is nested too deeply")
        stack.extend((child, depth + 1) for child in element)


def _parse_timestamp(value: str) -> datetime:
    """Parse an ISO 8601 timestamp and normalize it to UTC.

    Raises:
        _ImportPageError: If the value cannot be parsed.
    """
    normalized = value.strip()
    if not normalized:
        raise _ImportPageError("The revision timestamp is empty")
    if normalized.endswith(("Z", "z")):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        moment = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise _ImportPageError(f"Invalid revision timestamp: {value!r}") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def _validated_model(value: str | None) -> str:
    """Return a supported content model, defaulting to ``wikitext``.

    MediaWiki exports before 1.21 omit ``<model>``; those revisions are wikitext.

    Raises:
        _ImportPageError: If the named model is not importable.
    """
    if value is None or not value.strip():
        return ContentModel.WIKITEXT
    model = value.strip().casefold()
    if model not in ALLOWED_IMPORT_MODELS:
        allowed = ", ".join(sorted(ALLOWED_IMPORT_MODELS))
        raise _ImportPageError(f"Unsupported content model {value!r}; expected one of {allowed}")
    return model


def _validated_text(text_element: ElementTree.Element | None) -> str:
    """Return a revision's text after validating shape and byte size.

    Raises:
        _ImportPageError: If the element is missing, has child elements or is too
            large.
    """
    if text_element is None:
        raise _ImportPageError("A revision is missing its <text> element")
    if len(text_element):
        raise _ImportPageError("A revision <text> element must contain plain text")
    text = text_element.text or ""
    if len(text.encode("utf-8")) > MAX_IMPORT_TEXT_BYTES:
        raise _ImportPageError("A revision text exceeds the import text size limit")
    return text


def _parse_revision(element: ElementTree.Element, order: int) -> ParsedRevision | _RevisionFailure:
    """Parse one ``<revision>`` element into a value or a recorded failure."""
    timestamp: datetime | None = None
    raw_timestamp = _direct_text(element, "timestamp")
    try:
        if raw_timestamp:
            timestamp = _parse_timestamp(raw_timestamp)
        text = _validated_text(_child(element, "text"))
        model = _validated_model(_direct_text(element, "model"))
    except _ImportPageError as exc:
        return _RevisionFailure(message=str(exc), timestamp=timestamp, order=order)

    contributor = _child(element, "contributor")
    username = ""
    contributor_ip: str | None = None
    if contributor is not None:
        username = (_direct_text(contributor, "username") or "").strip()
        raw_ip = _direct_text(contributor, "ip")
        if raw_ip:
            try:
                contributor_ip = str(ipaddress.ip_address(raw_ip))
            except ValueError:
                contributor_ip = None
    comment = (_direct_text(element, "comment") or "")[:MAX_IMPORT_COMMENT_CHARS]
    return ParsedRevision(
        text=text,
        model=model,
        comment=comment,
        timestamp=timestamp,
        contributor_username=username[:150],
        contributor_ip=contributor_ip,
        order=order,
    )


def _latest_revision(
    revisions: list[ParsedRevision | _RevisionFailure],
) -> ParsedRevision | _RevisionFailure:
    """Return the revision with the greatest timestamp, last document order on ties."""

    def sort_key(item: ParsedRevision | _RevisionFailure) -> tuple[datetime, int]:
        return (item.timestamp or datetime.min.replace(tzinfo=UTC), item.order)

    return max(revisions, key=sort_key)


def _parse_page(element: ElementTree.Element) -> ParsedPage:
    """Parse one ``<page>`` element and select its latest revision.

    Structural problems with the page itself are reported in ``error``. A bad
    latest revision also becomes a page error, while malformed older revisions are
    ignored because only the latest revision is imported.
    """
    raw_title = _direct_text(element, "title") or ""
    raw_namespace = _direct_text(element, "ns")
    namespace = _DEFAULT_NAMESPACE
    if raw_namespace is not None:
        try:
            namespace = int(raw_namespace)
        except ValueError:
            return ParsedPage(
                title=raw_title,
                namespace=_DEFAULT_NAMESPACE,
                title_key=None,
                error=f"Invalid namespace value: {raw_namespace!r}",
            )

    if not raw_title:
        return ParsedPage(
            title=raw_title,
            namespace=namespace,
            title_key=None,
            error="A <page> element is missing its <title> element",
        )
    try:
        normalized = normalize_title(raw_title, namespace)
    except InvalidTitle as exc:
        return ParsedPage(
            title=raw_title,
            namespace=namespace,
            title_key=None,
            error=exc.message,
        )
    if raw_namespace is not None and normalized.namespace != namespace:
        return ParsedPage(
            title=normalized.display,
            namespace=namespace,
            title_key=None,
            error="The <ns> value does not match the title's namespace",
        )

    revision_elements = _children(element, "revision")
    if not revision_elements:
        return ParsedPage(
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            error="A <page> element has no <revision> elements",
        )
    if len(revision_elements) > MAX_IMPORT_REVISIONS_PER_PAGE:
        return ParsedPage(
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            error="A <page> element has too many revisions",
        )

    parsed_revisions = [
        _parse_revision(revision, index) for index, revision in enumerate(revision_elements)
    ]
    latest = _latest_revision(parsed_revisions)
    if isinstance(latest, _RevisionFailure):
        return ParsedPage(
            title=normalized.display,
            namespace=normalized.namespace,
            title_key=normalized.key,
            error=latest.message,
        )
    return ParsedPage(
        title=normalized.display,
        namespace=normalized.namespace,
        title_key=normalized.key,
        revision=latest,
    )


def parse_export(data: str | bytes) -> ParsedExport:
    """Parse a restricted MediaWiki XML export without touching the database.

    Raises:
        ImportValidationError: If the document is malformed, unsafe or outside the
            accepted subset.
    """
    text = _decode_document(data)
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise ImportValidationError(f"Malformed XML: {exc}") from exc

    if _local_name(root.tag) != "mediawiki":
        raise ImportValidationError("The root element must be <mediawiki>")
    version = root.get("version")
    if version is not None and version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ImportValidationError(f"Unsupported export schema version: {version!r}")
    _guard_tree(root)

    page_elements = _children(root, "page")
    if not page_elements:
        raise ImportValidationError("The document contains no <page> elements")
    if len(page_elements) > MAX_IMPORT_PAGES:
        raise ImportValidationError("The document contains too many pages")
    return ParsedExport(tuple(_parse_page(element) for element in page_elements))


def _validated_conflict(conflict: str) -> str:
    """Return the canonical conflict policy, accepting the ``createonly`` alias.

    Raises:
        ContentValidationError: If the policy is not supported.
    """
    if conflict == CONFLICT_CREATEONLY:
        return CONFLICT_NO_OVERWRITE
    if conflict not in CONFLICT_CHOICES:
        raise ContentValidationError("Unknown import conflict policy")
    return conflict


def _existing_page(namespace: int, title_key: str) -> Page | None:
    """Return the page that currently owns an active title, if any."""
    binding = (
        TitleBinding.objects.select_related("page", "page__current_revision")
        .filter(
            namespace=namespace,
            normalized_title=title_key,
            released_at__isnull=True,
        )
        .first()
    )
    return binding.page if binding is not None else None


def _free_title(namespace: int, base_title: str, claimed: set[tuple[int, str]]) -> str:
    """Return a free display title derived from ``base_title``.

    ``claimed`` holds title keys already assigned during this import run, so two
    pages in one document never receive the same generated title.

    Raises:
        _ImportPageError: If no free title can be found.
    """
    candidates = [f"{base_title} (imported)"]
    candidates.extend(
        f"{base_title} (imported {number})" for number in range(2, _MAX_FREE_TITLE_ATTEMPTS + 1)
    )
    for raw in candidates:
        try:
            normalized = normalize_title(raw, namespace)
        except InvalidTitle:
            continue
        if (normalized.namespace, normalized.key) in claimed:
            continue
        if TitleBinding.objects.filter(
            namespace=normalized.namespace,
            normalized_title=normalized.key,
            released_at__isnull=True,
        ).exists():
            continue
        return normalized.display
    raise _ImportPageError("No free title could be assigned")


def _resolve_contributor(username: str):
    """Return the local account named by ``username``, or ``None``."""
    if not username:
        return None
    user_model = get_user_model()
    return user_model.objects.filter(username=username, is_deleted=False).first()


def _apply_revision_metadata(revision: Revision, parsed: ParsedRevision) -> None:
    """Preserve timestamp and contributor information on an imported revision.

    The importing account remains the write actor for permission checks, hooks and
    the operation log. The revision header is then attributed to the contributor
    when that username maps to a local account, or kept as an anonymous name/IP.
    """
    updates: dict[str, Any] = {}
    if parsed.timestamp is not None:
        updates["created_at"] = parsed.timestamp

    contributor = _resolve_contributor(parsed.contributor_username)
    if contributor is not None:
        updates.update(
            author=contributor,
            author_name=contributor.get_username(),
            author_ip=None,
        )
    elif parsed.contributor_ip:
        updates.update(author=None, author_name="", author_ip=parsed.contributor_ip)
    elif parsed.contributor_username:
        updates.update(author=None, author_name=parsed.contributor_username, author_ip=None)

    if updates:
        Revision.objects.filter(pk=revision.pk).update(**updates)


def _create_imported_page(
    *,
    page: ParsedPage,
    revision: ParsedRevision,
    title: str,
    performer,
    dry_run: bool,
) -> ImportPageResult:
    """Create a new page from an imported revision, or report that it would be created."""
    namespace = page.namespace
    normalized = normalize_title(title, namespace)
    if not can(
        performer,
        "edit",
        title=normalized.display,
        namespace=normalized.namespace,
        title_key=normalized.key,
    ):
        return ImportPageResult(
            title=normalized.display,
            namespace=namespace,
            status=STATUS_ERROR,
            message="You may not create this page",
        )
    if dry_run:
        return ImportPageResult(
            title=normalized.display,
            namespace=namespace,
            status=STATUS_WOULD_CREATE,
        )
    try:
        created = create_page(
            title=normalized.display,
            main_content=revision.text,
            author=performer,
            content_model=revision.model,
            namespace=namespace,
            comment=revision.comment,
        ).value
    except DomainError as exc:
        return ImportPageResult(
            title=normalized.display,
            namespace=namespace,
            status=STATUS_ERROR,
            message=exc.message,
        )
    current = created.current_revision
    if current is not None:
        _apply_revision_metadata(current, revision)
    return ImportPageResult(
        title=normalized.display,
        namespace=namespace,
        status=STATUS_CREATED,
        page_id=created.pk,
        revision_id=created.current_revision_id,
    )


def _update_imported_page(
    *,
    page: ParsedPage,
    revision: ParsedRevision,
    existing: Page,
    performer,
    dry_run: bool,
) -> ImportPageResult:
    """Add an imported revision to an existing page, or report that it would be added."""
    title = existing.primary_title or page.title
    if existing.is_deleted or existing.is_suppressed:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message="The existing page is deleted or suppressed",
        )
    if existing.current_revision_id is None or existing.current_revision is None:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message="The existing page has no current revision",
        )
    current_main = get_revision_state(existing.current_revision).get(SlotRole.MAIN)
    if current_main is None:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message="The existing page has no main slot",
        )
    if current_main.content_model != revision.model:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message=(
                "The imported content model does not match the existing page "
                f"({revision.model} != {current_main.content_model})"
            ),
        )
    if not can(performer, "edit", existing) or not can_reuse_current_content(performer, existing):
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message="You may not edit this page",
        )
    if dry_run:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_WOULD_UPDATE,
            page_id=existing.pk,
        )
    try:
        updated = edit_page(
            page_id=existing.pk,
            author=performer,
            base_revid=existing.current_revision_id,
            main=revision.text,
            comment=revision.comment,
        ).value
    except DomainError as exc:
        return ImportPageResult(
            title=title,
            namespace=existing.namespace,
            status=STATUS_ERROR,
            message=exc.message,
        )
    _apply_revision_metadata(updated, revision)
    return ImportPageResult(
        title=title,
        namespace=existing.namespace,
        status=STATUS_UPDATED,
        page_id=existing.pk,
        revision_id=updated.pk,
    )


def _import_page(
    *,
    page: ParsedPage,
    performer,
    conflict: str,
    assign_free_titles: bool,
    dry_run: bool,
    claimed: set[tuple[int, str]],
) -> ImportPageResult:
    """Import one parsed page according to the conflict policy."""
    if page.error is not None or page.revision is None or page.title_key is None:
        return ImportPageResult(
            title=page.title,
            namespace=page.namespace,
            status=STATUS_ERROR,
            message=page.error or "The page has no importable revision",
        )

    key = (page.namespace, page.title_key)
    if key in claimed:
        return ImportPageResult(
            title=page.title,
            namespace=page.namespace,
            status=STATUS_SKIPPED,
            message="The document contains this title more than once",
        )

    existing = _existing_page(page.namespace, page.title_key)
    if existing is not None:
        if conflict == CONFLICT_NO_OVERWRITE:
            if not assign_free_titles:
                return ImportPageResult(
                    title=page.title,
                    namespace=page.namespace,
                    status=STATUS_SKIPPED,
                    message="A page with this title already exists",
                )
            try:
                free_title = _free_title(page.namespace, page.title, claimed)
            except _ImportPageError as exc:
                return ImportPageResult(
                    title=page.title,
                    namespace=page.namespace,
                    status=STATUS_ERROR,
                    message=str(exc),
                )
            free_normalized = normalize_title(free_title, page.namespace)
            claimed.add((free_normalized.namespace, free_normalized.key))
            return _create_imported_page(
                page=page,
                revision=page.revision,
                title=free_title,
                performer=performer,
                dry_run=dry_run,
            )
        claimed.add(key)
        return _update_imported_page(
            page=page,
            revision=page.revision,
            existing=existing,
            performer=performer,
            dry_run=dry_run,
        )

    claimed.add(key)
    return _create_imported_page(
        page=page,
        revision=page.revision,
        title=page.title,
        performer=performer,
        dry_run=dry_run,
    )


def import_xml(
    *,
    data: str | bytes,
    performer,
    conflict: str = CONFLICT_NO_OVERWRITE,
    assign_free_titles: bool = False,
    dry_run: bool = False,
) -> ImportResult:
    """Import the latest revision of every page in a restricted XML document.

    The caller must hold ``core.import_data``. Each page is then written through
    :func:`create_page` or :func:`edit_page` as the importing account, so ordinary
    edit permission, protection, blocks, blacklists and hooks still apply per
    page. Expected per-page failures are recorded in the result and do not abort
    the remaining pages. ``dry_run`` parses and evaluates every page without
    writing anything.

    ``conflict`` is ``overwrite`` (create a new revision on an existing page) or
    ``no_overwrite``/``createonly`` (skip an existing title). ``assign_free_titles``
    derives a free title such as ``Title (imported)`` instead of skipping when an
    existing page owns the imported title.

    Raises:
        PermissionDenied: If the performer may not import.
        ContentValidationError: If the conflict policy is unknown.
        ImportValidationError: If the document is malformed, unsafe or outside the
            accepted subset.
    """
    require(performer, "import")
    policy = _validated_conflict(conflict)
    parsed = parse_export(data)
    claimed: set[tuple[int, str]] = set()
    # A bulk import is one operator action guarded by ``core.import_data``, so the
    # per-page internal edits must not consume the importing account's edit quota.
    with rate_limits_exempt():
        results = tuple(
            _import_page(
                page=page,
                performer=performer,
                conflict=policy,
                assign_free_titles=assign_free_titles,
                dry_run=dry_run,
                claimed=claimed,
            )
            for page in parsed.pages
        )
    return ImportResult(
        dry_run=dry_run,
        conflict=policy,
        assign_free_titles=assign_free_titles,
        pages=results,
    )


__all__ = [
    "ALLOWED_IMPORT_MODELS",
    "CONFLICT_CHOICES",
    "CONFLICT_CREATEONLY",
    "CONFLICT_NO_OVERWRITE",
    "CONFLICT_OVERWRITE",
    "ImportPageResult",
    "ImportResult",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_TEXT_BYTES",
    "ParsedExport",
    "ParsedPage",
    "ParsedRevision",
    "STATUS_CREATED",
    "STATUS_ERROR",
    "STATUS_SKIPPED",
    "STATUS_UPDATED",
    "STATUS_WOULD_CREATE",
    "STATUS_WOULD_UPDATE",
    "import_xml",
    "parse_export",
]
