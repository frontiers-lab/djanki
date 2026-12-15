"""MediaWiki-compatible XML export of pages and their visible revisions (ADR 0054).

The exporter writes the subset of the ``mediawiki`` 0.10 schema that
:mod:`apps.core.services.xml_import` can safely consume: site information, one
``page`` element per selected page and one ``revision`` element per visible
revision. It never follows redirects when resolving an explicit title, matching
MediaWiki ``Special:Export``: exporting the title of a redirect exports the
redirect page itself.

Read permission is enforced twice. :func:`select_export_pages` checks the
site-level right and drops pages the caller may not read, and
:func:`stream_export` re-checks each page while producing chunks so a page that
becomes suppressed between selection and streaming is omitted.
"""

from __future__ import annotations

import importlib.metadata
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import timezone

from django.conf import settings

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import ContentValidationError, InvalidTitle
from apps.core.models.content import Content
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import is_known_namespace
from apps.core.permissions import can, can_review_suppressed, require
from apps.core.selectors import active_primary_bindings_prefetch
from apps.core.services.revisions import get_revision_state
from apps.core.titles import normalize_title

DEFAULT_EXPORT_LIMIT = 100
"""Pages exported when the caller does not supply a limit."""

MAX_EXPORT_LIMIT = 1000
"""Hard upper bound for pages in one export selection."""

XML_NAMESPACE = "http://www.mediawiki.org/xml/export-0.10/"
"""Default namespace of the MediaWiki export 0.10 schema."""

SCHEMA_LOCATION = (
    "http://www.mediawiki.org/xml/export-0.10/ " "http://www.mediawiki.org/xml/export-0.10.xsd"
)
"""``xsi:schemaLocation`` value advertised on the root element."""

FORMAT_BY_MODEL: dict[str, str] = {
    ContentModel.WIKITEXT: "text/x-wiki",
    ContentModel.MARKDOWN: "text/markdown",
    ContentModel.TEXT: "text/plain",
    ContentModel.CSS: "text/css",
    ContentModel.JS: "text/javascript",
    ContentModel.JSON: "application/json",
}
"""MediaWiki ``<format>`` values for Djanki content models."""

_XML_INVALID_CHARACTERS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff￾￿]")
"""Characters XML 1.0 forbids even when escaped; replaced with U+FFFD."""


@dataclass(frozen=True)
class ExportSelection:
    """The pages selected for export and whether the limit truncated them."""

    pages: tuple[Page, ...]
    truncated: bool


def _validated_limit(limit: int | None) -> int:
    """Return a page limit clamped to ``1..MAX_EXPORT_LIMIT``.

    Raises:
        ContentValidationError: If the supplied value is not an integer.
    """
    if limit is None:
        return DEFAULT_EXPORT_LIMIT
    if isinstance(limit, bool):
        raise ContentValidationError("Export limit must be an integer")
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ContentValidationError("Export limit must be an integer") from exc
    return max(1, min(value, MAX_EXPORT_LIMIT))


def _validated_namespace(namespace: int) -> int:
    """Return a registered namespace id.

    Raises:
        ContentValidationError: If the value is not a known namespace id.
    """
    if isinstance(namespace, bool) or not isinstance(namespace, int):
        raise ContentValidationError("Namespace must be an integer")
    if not is_known_namespace(namespace):
        raise ContentValidationError("Unknown namespace")
    return namespace


def _normalized_prefix(prefix: str) -> str:
    """Return a case-folded title prefix for ``TitleBinding`` matching.

    Raises:
        ContentValidationError: If the prefix is not a non-blank string.
    """
    if not isinstance(prefix, str) or not prefix.strip():
        raise ContentValidationError("A title prefix is required")
    normalized = unicodedata.normalize("NFC", prefix).replace("_", " ")
    normalized = " ".join(normalized.split())
    if not normalized:
        raise ContentValidationError("A title prefix is required")
    return normalized.casefold()


def _binding_for_title(raw_title: str, namespace: int) -> TitleBinding | None:
    """Return the active binding for one explicit title, without following redirects.

    Invalid titles are ignored so one bad line in a multi-title export does not
    fail the whole request.
    """
    try:
        normalized = normalize_title(raw_title, namespace)
    except InvalidTitle:
        return None
    return (
        TitleBinding.objects.select_related("page", "page__current_revision")
        .filter(
            namespace=normalized.namespace,
            normalized_title=normalized.key,
            released_at__isnull=True,
        )
        .first()
    )


def _prefix_bindings(namespace: int, prefix: str, limit: int) -> tuple[list[TitleBinding], bool]:
    """Return active primary bindings matching ``prefix`` and whether more exist.

    One extra row is fetched so truncation is detected without a count query.
    """
    queryset = (
        TitleBinding.objects.filter(
            namespace=namespace,
            is_primary=True,
            released_at__isnull=True,
            normalized_title__startswith=prefix,
        )
        .select_related("page", "page__current_revision")
        .order_by("-page_id")
    )
    rows = list(queryset[: limit + 1])
    return rows[:limit], len(rows) > limit


def _with_export_relations(pages: Sequence[Page]) -> list[Page]:
    """Reload pages with the relations the exporter renders, preserving order."""
    if not pages:
        return []
    page_ids = [page.pk for page in pages]
    reloaded = (
        Page.objects.filter(pk__in=page_ids)
        .select_related("current_revision")
        .prefetch_related(
            active_primary_bindings_prefetch(),
            "current_revision__slots__content",
        )
    )
    by_id = {page.pk: page for page in reloaded}
    return [by_id[page_id] for page_id in page_ids if page_id in by_id]


def select_export_pages(
    *,
    user,
    titles: Sequence[str] | None = None,
    prefix: str | None = None,
    namespace: int = 0,
    limit: int | None = None,
) -> ExportSelection:
    """Select readable pages for an export without writing anything.

    ``titles`` are resolved through active title bindings in input order; a title
    that does not exist, is deleted or names a page the caller may not read is
    skipped. ``prefix`` adds active primary titles in ``namespace`` whose
    case-folded normalized title starts with the prefix. Explicit titles win over
    prefix matches and duplicates are removed. ``limit`` caps the union and is
    clamped to 1–1000.

    Raises:
        PermissionDenied: If the caller may not read the wiki or lacks the
            ``core.export_data`` right.
        ContentValidationError: If the namespace, prefix or limit is invalid.
    """
    require(user, "read")
    require(user, "export")
    namespace_value = _validated_namespace(namespace)
    limit_value = _validated_limit(limit)
    selected: list[Page] = []
    seen: set[int] = set()
    truncated = False

    for raw_title in titles or ():
        if len(selected) >= limit_value:
            truncated = True
            break
        binding = _binding_for_title(raw_title, namespace_value)
        if binding is None or binding.page.is_deleted:
            continue
        page = binding.page
        if page.pk in seen or not can(user, "read", page):
            continue
        seen.add(page.pk)
        selected.append(page)

    if prefix is not None and len(selected) < limit_value:
        normalized_prefix = _normalized_prefix(prefix)
        remaining = limit_value - len(selected)
        bindings, prefix_truncated = _prefix_bindings(namespace_value, normalized_prefix, remaining)
        truncated = truncated or prefix_truncated
        for binding in bindings:
            page = binding.page
            if page.pk in seen or page.is_deleted or not can(user, "read", page):
                continue
            seen.add(page.pk)
            selected.append(page)
    elif prefix is not None:
        truncated = True

    return ExportSelection(pages=tuple(_with_export_relations(selected)), truncated=truncated)


def _xml_text(value: str) -> str:
    """Escape character data and replace characters XML 1.0 cannot carry."""
    sanitized = _XML_INVALID_CHARACTERS.sub("�", value)
    return sanitized.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _attribute(value: str) -> str:
    """Escape an attribute value, including double quotes."""
    return _xml_text(value).replace('"', "&quot;")


def _iso_timestamp(revision: Revision) -> str:
    """Return a revision's creation time as an ISO 8601 UTC timestamp."""
    moment = revision.created_at
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _generator_version() -> str:
    """Return the application version advertised in ``<generator>``."""
    try:
        return f"Djanki {importlib.metadata.version('djanki')}"
    except importlib.metadata.PackageNotFoundError:
        return "Djanki"


def _siteinfo(base_url: str) -> str:
    """Render the ``<siteinfo>`` block for the export root."""
    site_name = _xml_text(SiteConfig.get_solo().site_name)
    base = _xml_text(base_url)
    return (
        "  <siteinfo>\n"
        f"    <sitename>{site_name}</sitename>\n"
        f"    <base>{base}</base>\n"
        f"    <generator>{_xml_text(_generator_version())}</generator>\n"
        "    <case>first-letter</case>\n"
        "  </siteinfo>\n"
    )


def _header(*, lang: str, base_url: str) -> str:
    """Render the XML declaration, root element and site information."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<mediawiki xmlns="{XML_NAMESPACE}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xsi:schemaLocation="{SCHEMA_LOCATION}" '
        f'version="0.10" xml:lang="{_attribute(lang)}">\n'
        f"{_siteinfo(base_url)}"
    )


def _contributor(revision: Revision) -> str:
    """Render a revision's ``<contributor>`` block.

    A registered author is exported with the current username and local id so an
    import can map the revision back to that account. Anonymous edits keep the
    stored IP or the recorded author name.
    """
    if revision.author_id is not None and revision.author is not None:
        username = revision.author.get_username()
        return (
            "      <contributor>\n"
            f"        <username>{_xml_text(username)}</username>\n"
            f"        <id>{revision.author_id}</id>\n"
            "      </contributor>\n"
        )
    if revision.author_ip:
        return (
            "      <contributor>\n"
            f"        <ip>{_xml_text(str(revision.author_ip))}</ip>\n"
            "      </contributor>\n"
        )
    if revision.author_name:
        return (
            "      <contributor>\n"
            f"        <username>{_xml_text(revision.author_name)}</username>\n"
            "      </contributor>\n"
        )
    return "      <contributor>\n        <username></username>\n      </contributor>\n"


def _render_revision(revision: Revision, content: Content) -> str:
    """Render one ``<revision>`` element from its header and main content."""
    lines = [
        "    <revision>",
        f"      <id>{revision.pk}</id>",
    ]
    if revision.parent_revision_id is not None:
        lines.append(f"      <parentid>{revision.parent_revision_id}</parentid>")
    lines.append(f"      <timestamp>{_iso_timestamp(revision)}</timestamp>")
    lines.append(_contributor(revision).rstrip("\n"))
    lines.append(f"      <comment>{_xml_text(revision.comment)}</comment>")
    if revision.minor:
        lines.append("      <minor />")
    lines.append(f"      <model>{_xml_text(content.content_model)}</model>")
    lines.append(
        f"      <format>{FORMAT_BY_MODEL.get(content.content_model, 'text/plain')}</format>"
    )
    lines.append(
        f'      <text bytes="{len(content.data.encode("utf-8"))}" '
        f'xml:space="preserve">{_xml_text(content.data)}</text>'
    )
    lines.append(f"      <sha1>{_xml_text(content.sha1)}</sha1>")
    lines.append("    </revision>")
    return "\n".join(lines)


def _visible_revisions(page: Page, user, *, history: bool) -> list[Revision]:
    """Return the revisions of ``page`` the caller may export.

    Current-revision mode returns only the page pointer. History mode returns
    oldest first. Suppressed or deleted revisions are hidden from callers without
    ``core.suppress_page``.
    """
    if not history:
        revision = page.current_revision
        if revision is None:
            return []
        if revision.deleted and not can_review_suppressed(user):
            return []
        return [revision]

    queryset = page.revisions.select_related("author").order_by("page_rev_number")
    if not can_review_suppressed(user):
        queryset = queryset.exclude(suppressed=True).exclude(deleted=True)
    return list(queryset)


def _render_page(page: Page, user, *, history: bool) -> str:
    """Render one ``<page>`` element, including every visible revision."""
    title = page.primary_title
    if not title:
        return ""
    revisions = _visible_revisions(page, user, history=history)
    if not revisions:
        return ""
    lines = [
        "  <page>",
        f"    <title>{_xml_text(title)}</title>",
        f"    <ns>{page.namespace}</ns>",
        f"    <id>{page.pk}</id>",
    ]
    for revision in revisions:
        slots = {slot.role: slot.content for slot in revision.slots.all()}
        content = slots.get(SlotRole.MAIN)
        if content is None:
            content = get_revision_state(revision)[SlotRole.MAIN]
        lines.append(_render_revision(revision, content))
    lines.append("  </page>\n")
    return "\n".join(lines)


def stream_export(
    *,
    selection: ExportSelection,
    user,
    history: bool = False,
    lang: str | None = None,
    base_url: str | None = None,
) -> Iterator[str]:
    """Yield an XML export document one chunk at a time.

    Permission is checked eagerly before the iterator is returned, so a caller
    cannot obtain a streaming response it is not allowed to read. Each page is
    checked again while serializing.

    Raises:
        PermissionDenied: If the caller may not read the wiki or lacks the
            ``core.export_data`` right.
    """
    require(user, "read")
    language = lang or getattr(settings, "LANGUAGE_CODE", "en") or "en"
    base = base_url or getattr(settings, "DJANKI_SITE_URL", "") or "/"
    if not str(base).endswith("/"):
        base = f"{base}/"
    return _iter_export(
        selection=selection,
        user=user,
        history=history,
        lang=str(language).replace("_", "-").split("-")[0],
        base_url=str(base),
    )


def _iter_export(
    *,
    selection: ExportSelection,
    user,
    history: bool,
    lang: str,
    base_url: str,
) -> Iterator[str]:
    """Yield the header, visible pages and the closing root element."""
    yield _header(lang=lang, base_url=base_url)
    for page in selection.pages:
        if not can(user, "read", page):
            continue
        chunk = _render_page(page, user, history=history)
        if chunk:
            yield chunk
    yield "</mediawiki>\n"


def export_xml(
    *,
    selection: ExportSelection,
    user,
    history: bool = False,
    lang: str | None = None,
    base_url: str | None = None,
) -> str:
    """Return a complete export document as one string (for small exports/tests)."""
    return "".join(
        stream_export(
            selection=selection,
            user=user,
            history=history,
            lang=lang,
            base_url=base_url,
        )
    )


__all__ = [
    "DEFAULT_EXPORT_LIMIT",
    "MAX_EXPORT_LIMIT",
    "ExportSelection",
    "export_xml",
    "select_export_pages",
    "stream_export",
]
