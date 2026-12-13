"""Bulk literal or regular-expression replacement across current page text (ADR 0066).

``preview_text`` scans the current ``main`` slot of live pages and reports every
page whose text matches a literal string or a regular expression, together with a
short context excerpt. ``replace_text`` reuses that preview and writes one ordinary
revision per selected page through :func:`apps.core.services.pages.edit_page`, so
permission, protection, blocks, blacklists, hooks, tags and the operation log all
behave exactly like a normal edit.

The scanner is deliberately bounded: one run inspects at most ``MAX_REPLACE_LIMIT``
pages and refuses to rewrite a page with more than ``MAX_MATCHES_PER_PAGE`` matches.
A page that one caller may not edit is reported as skipped instead of aborting the
batch, and every page keeps its own transaction, so an expected failure on one page
does not roll back edits already committed for the others.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from django.db.models import Prefetch, QuerySet

from apps.core.constants import SlotRole
from apps.core.exceptions import ContentValidationError, DomainError, InvalidTitle
from apps.core.models.page import Page
from apps.core.models.slot import RevisionSlot
from apps.core.namespaces import CATEGORY, is_known_namespace
from apps.core.permissions import can, can_reuse_current_content, require
from apps.core.selectors import active_primary_bindings_prefetch
from apps.core.services.pages import edit_page
from apps.core.services.revisions import edit_conflict
from apps.core.titles import normalize_title

DEFAULT_REPLACE_LIMIT = 100
"""Pages inspected by one preview or replace run when no limit is supplied."""

MAX_REPLACE_LIMIT = 500
"""Hard upper bound for pages inspected by one preview or replace run."""

MAX_PATTERN_LENGTH = 500
"""Largest accepted search string or regular expression, in characters."""

MAX_REPLACEMENT_LENGTH = 1000
"""Largest accepted replacement template, in characters."""

MAX_MATCHES_PER_PAGE = 1000
"""A page with more matches than this is reported and never rewritten."""

CONTEXT_RADIUS = 80
"""Characters of surrounding text shown on each side of the first match."""

STATUS_UPDATED = "updated"
"""The page received a new revision."""

STATUS_SKIPPED = "skipped"
"""The page matched but was intentionally left unchanged."""

STATUS_FAILED = "failed"
"""The page was attempted and the write failed."""

SKIP_PERMISSION = "permission"
"""The performer may not edit the page (protection, block or interface namespace)."""

SKIP_TOO_MANY = "too_many_matches"
"""The page has more matches than :data:`MAX_MATCHES_PER_PAGE`."""

SKIP_NO_MATCH = "no_match"
"""The text no longer matches when the replacement is applied."""

SKIP_NO_REVISION = "no_revision"
"""The page has no current revision or no main slot."""

_SLOT_PREFETCH = Prefetch(
    "current_revision__slots",
    queryset=RevisionSlot.objects.select_related("content"),
    to_attr="replace_text_slots",
)
"""Load every slot of the current revision in one query for the scan loop."""


class _TooManyMatches(Exception):
    """Internal signal that a page exceeds the per-page match ceiling."""


@dataclass(frozen=True)
class ReplaceMatch:
    """One page matched by a replacement preview."""

    page_id: int
    title: str
    namespace: int
    base_revid: int
    match_count: int
    context: str
    replaceable: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class ReplacePreview:
    """Every page a search matched, without changing anything."""

    search: str
    replacement: str
    namespace: int | None
    category: str
    regex: bool
    case_sensitive: bool
    limit: int
    matches: tuple[ReplaceMatch, ...]
    truncated: bool

    @property
    def replaceable_count(self) -> int:
        """Return how many matched pages the performer may rewrite."""
        return sum(1 for match in self.matches if match.replaceable)

    @property
    def match_count(self) -> int:
        """Return the number of occurrences across every matched page."""
        return sum(match.match_count for match in self.matches)


@dataclass(frozen=True)
class ReplaceOutcome:
    """The per-page outcome of one replacement run."""

    page_id: int
    title: str
    namespace: int
    status: str
    match_count: int = 0
    revision_id: int | None = None
    message: str = ""


@dataclass(frozen=True)
class ReplaceResult:
    """The per-page outcome of a replacement run."""

    search: str
    replacement: str
    namespace: int | None
    category: str
    regex: bool
    case_sensitive: bool
    limit: int
    outcomes: tuple[ReplaceOutcome, ...]

    @property
    def updated_count(self) -> int:
        """Return how many pages received a new revision."""
        return sum(1 for outcome in self.outcomes if outcome.status == STATUS_UPDATED)

    @property
    def skipped_count(self) -> int:
        """Return how many matched pages were left unchanged."""
        return sum(1 for outcome in self.outcomes if outcome.status == STATUS_SKIPPED)

    @property
    def failed_count(self) -> int:
        """Return how many pages were attempted and failed."""
        return sum(1 for outcome in self.outcomes if outcome.status == STATUS_FAILED)

    @property
    def match_count(self) -> int:
        """Return the number of occurrences replaced across updated pages."""
        return sum(
            outcome.match_count for outcome in self.outcomes if outcome.status == STATUS_UPDATED
        )


def _validated_limit(limit: int | None) -> int:
    """Return a page limit clamped to ``1..MAX_REPLACE_LIMIT``.

    Raises:
        ContentValidationError: If the supplied value is not an integer.
    """
    if limit is None:
        return DEFAULT_REPLACE_LIMIT
    if isinstance(limit, bool):
        raise ContentValidationError("Limit must be an integer")
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ContentValidationError("Limit must be an integer") from exc
    return max(1, min(value, MAX_REPLACE_LIMIT))


def _validated_namespace(namespace: int | None) -> int | None:
    """Return a registered namespace id or ``None`` for every namespace.

    Raises:
        ContentValidationError: If the value is not ``None`` or a known namespace id.
    """
    if namespace is None:
        return None
    if isinstance(namespace, bool) or not isinstance(namespace, int):
        raise ContentValidationError("Namespace must be an integer")
    if not is_known_namespace(namespace):
        raise ContentValidationError("Unknown namespace")
    return namespace


def _validated_search(search: str) -> str:
    """Return a non-empty search string within :data:`MAX_PATTERN_LENGTH`.

    Raises:
        ContentValidationError: If the value is not a non-blank string or is too long.
    """
    if not isinstance(search, str) or not search.strip():
        raise ContentValidationError("A search string is required")
    if len(search) > MAX_PATTERN_LENGTH:
        raise ContentValidationError(
            f"The search string must be at most {MAX_PATTERN_LENGTH} characters"
        )
    return search


def _validated_replacement(replacement: str) -> str:
    """Return a replacement string within :data:`MAX_REPLACEMENT_LENGTH`.

    Raises:
        ContentValidationError: If the value is not a string or is too long.
    """
    if not isinstance(replacement, str):
        raise ContentValidationError("The replacement must be a string")
    if len(replacement) > MAX_REPLACEMENT_LENGTH:
        raise ContentValidationError(
            f"The replacement must be at most {MAX_REPLACEMENT_LENGTH} characters"
        )
    return replacement


def _validated_category(category: str | None) -> tuple[str, str] | None:
    """Return ``(display, key)`` for a ``Category:`` filter, or ``None``.

    A bare name is normalized in the Category namespace, matching how category
    properties are stored. The key is the case-folded form used by
    ``CategoryBinding``.

    Raises:
        ContentValidationError: If the value is not a usable Category title.
    """
    if category is None:
        return None
    if not isinstance(category, str):
        raise ContentValidationError("Category must be a string")
    raw = category.strip()
    if not raw:
        return None
    try:
        normalized = normalize_title(raw, CATEGORY)
    except InvalidTitle as exc:
        raise ContentValidationError("Invalid category title") from exc
    if normalized.namespace != CATEGORY:
        raise ContentValidationError("The category must be in the Category namespace")
    return normalized.display, normalized.key


def _compile_pattern(*, search: str, regex: bool, case_sensitive: bool) -> re.Pattern[str]:
    """Compile the search into a pattern, escaping it in literal mode.

    Raises:
        ContentValidationError: If a regular expression does not compile.
    """
    flags = 0 if case_sensitive else re.IGNORECASE
    source = search if regex else re.escape(search)
    try:
        return re.compile(source, flags)
    except re.error as exc:
        raise ContentValidationError(f"Invalid regular expression: {exc}") from exc


def _match_context(text: str, match: re.Match[str]) -> str:
    """Return a short excerpt around ``match`` with ellipses at each cut edge."""
    start = max(match.start() - CONTEXT_RADIUS, 0)
    end = min(match.end() + CONTEXT_RADIUS, len(text))
    prefix = "…" if start else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _rewritten_text(
    *,
    pattern: re.Pattern[str],
    text: str,
    replacement: str,
    regex: bool,
) -> tuple[str, list[re.Match[str]]]:
    """Return the rewritten text and its matches, bounded by the per-page ceiling.

    Literal mode substitutes the replacement verbatim, so a backslash has no special
    meaning. Regular-expression mode expands backreferences through
    :meth:`re.Match.expand`.

    Raises:
        _TooManyMatches: If the text contains more than ``MAX_MATCHES_PER_PAGE``
            matches.
        ContentValidationError: If a regular-expression replacement template is
            invalid.
    """
    matches = list(itertools.islice(pattern.finditer(text), MAX_MATCHES_PER_PAGE + 1))
    if len(matches) > MAX_MATCHES_PER_PAGE:
        raise _TooManyMatches
    if not matches:
        return text, []

    parts: list[str] = []
    cursor = 0
    try:
        for match in matches:
            parts.append(text[cursor : match.start()])
            parts.append(match.expand(replacement) if regex else replacement)
            cursor = match.end()
    except re.error as exc:
        raise ContentValidationError(f"Invalid replacement template: {exc}") from exc
    parts.append(text[cursor:])
    return "".join(parts), matches


def _main_text(page: Page) -> str | None:
    """Return the current revision's ``main`` slot text, or ``None``."""
    revision = page.current_revision
    if revision is None:
        return None
    slots = getattr(revision, "replace_text_slots", None)
    if slots is None:
        slots = list(revision.slots.select_related("content"))
    for slot in slots:
        if slot.role == SlotRole.MAIN:
            return slot.content.text
    return None


def _candidate_pages(
    *,
    namespace: int | None,
    category_key: str | None,
    limit: int,
) -> tuple[list[Page], bool]:
    """Return the live pages to inspect and whether more exist beyond ``limit``.

    Only pages with a visible current revision are considered. An optional
    namespace filter and an optional active ``CategoryBinding`` filter narrow the
    set before the bounded scan. One extra row is fetched so truncation is detected
    without a separate count query.
    """
    queryset: QuerySet[Page] = (
        Page.objects.filter(
            is_deleted=False,
            is_suppressed=False,
            current_revision__isnull=False,
        )
        .exclude(current_revision__suppressed=True)
        .select_related("current_revision")
        .prefetch_related(_SLOT_PREFETCH, active_primary_bindings_prefetch())
        .order_by("pk")
    )
    if namespace is not None:
        queryset = queryset.filter(namespace=namespace)
    if category_key is not None:
        queryset = queryset.filter(
            category_bindings__namespace=CATEGORY,
            category_bindings__normalized_title=category_key,
            category_bindings__released_at__isnull=True,
        ).distinct()
    pages = list(queryset[: limit + 1])
    return pages[:limit], len(pages) > limit


def _page_title(page: Page) -> str:
    """Return the page's primary title, falling back to its id."""
    return page.primary_title or f"Page {page.pk}"


def preview_text(
    *,
    search: str,
    replacement: str = "",
    performer,
    namespace: int | None = None,
    category: str | None = None,
    regex: bool = False,
    case_sensitive: bool = False,
    limit: int | None = None,
) -> ReplacePreview:
    """Find pages whose current main-slot text matches, without writing anything.

    The caller must hold the global ``core.edit_page`` right. Each matched page is
    annotated with whether the performer may edit it; pages they may not edit stay
    in the preview with ``replaceable=False`` so the UI can explain the skip.
    A page with more than :data:`MAX_MATCHES_PER_PAGE` matches is reported as
    skipped rather than rewritten.

    Args:
        search: Literal text, or a regular expression when ``regex`` is true.
        replacement: Replacement text recorded in the preview only; literal mode
            treats it verbatim and regex mode accepts backreferences.
        performer: The account the per-page permission check is evaluated for.
        namespace: Optional namespace id to restrict the scan.
        category: Optional ``Category:`` title whose members are scanned.
        regex: Treat ``search`` (and the replacement template) as a regular
            expression.
        case_sensitive: Match case exactly instead of case-insensitively.
        limit: Maximum pages inspected, clamped to 1–500.

    Raises:
        PermissionDenied: If the performer may not edit.
        ContentValidationError: If the search, replacement, namespace, category or
            regular expression is invalid.
    """
    require(performer, "edit")
    search_value = _validated_search(search)
    replacement_value = _validated_replacement(replacement)
    namespace_value = _validated_namespace(namespace)
    category_value = _validated_category(category)
    limit_value = _validated_limit(limit)
    pattern = _compile_pattern(
        search=search_value,
        regex=regex,
        case_sensitive=case_sensitive,
    )
    pages, truncated = _candidate_pages(
        namespace=namespace_value,
        category_key=category_value[1] if category_value is not None else None,
        limit=limit_value,
    )

    matches: list[ReplaceMatch] = []
    for page in pages:
        revision = page.current_revision
        text = _main_text(page)
        if revision is None or text is None:
            continue
        try:
            _, page_matches = _rewritten_text(
                pattern=pattern,
                text=text,
                replacement=replacement_value,
                regex=regex,
            )
        except _TooManyMatches:
            matches.append(
                ReplaceMatch(
                    page_id=page.pk,
                    title=_page_title(page),
                    namespace=page.namespace,
                    base_revid=revision.pk,
                    match_count=MAX_MATCHES_PER_PAGE + 1,
                    context="",
                    replaceable=False,
                    skip_reason=SKIP_TOO_MANY,
                )
            )
            continue
        if not page_matches:
            continue
        skip_reason: str | None = None
        if not can(performer, "edit", page) or not can_reuse_current_content(performer, page):
            skip_reason = SKIP_PERMISSION
        matches.append(
            ReplaceMatch(
                page_id=page.pk,
                title=_page_title(page),
                namespace=page.namespace,
                base_revid=revision.pk,
                match_count=len(page_matches),
                context=_match_context(text, page_matches[0]),
                replaceable=skip_reason is None,
                skip_reason=skip_reason,
            )
        )

    return ReplacePreview(
        search=search_value,
        replacement=replacement_value,
        namespace=namespace_value,
        category=category_value[0] if category_value is not None else "",
        regex=regex,
        case_sensitive=case_sensitive,
        limit=limit_value,
        matches=tuple(matches),
        truncated=truncated,
    )


def _selected_matches(
    preview: ReplacePreview,
    page_ids: Collection[int] | None,
) -> list[ReplaceMatch]:
    """Return the previewed matches a caller selected, preserving preview order.

    ``None`` selects every previewed page, including rows that were already marked
    as skipped. An explicit collection intersects with the preview; ids that were
    not previewed are ignored.
    """
    if page_ids is None:
        return list(preview.matches)
    wanted = {int(page_id) for page_id in page_ids}
    return [match for match in preview.matches if match.page_id in wanted]


def apply_replacements(
    *,
    preview: ReplacePreview,
    performer,
    summary: str = "",
    minor: bool = False,
    tags: Sequence[str] | None = None,
    page_ids: Collection[int] | None = None,
) -> ReplaceResult:
    """Apply a previewed replacement, one ordinary revision per selected page.

    Each page is reloaded and rewritten through
    :func:`apps.core.services.pages.edit_page` with the previewed revision id as
    ``base_revid``. A page that changed since the preview therefore raises the
    standard ``edit_conflict``, which is reported as a failed outcome instead of
    overwriting the newer revision. Expected domain failures are isolated per page;
    unexpected exceptions are not swallowed.

    Args:
        preview: The result of :func:`preview_text`.
        performer: The account performing the edits.
        summary: Edit summary recorded on every new revision.
        minor: Mark every new revision as minor.
        tags: Optional change tags applied to every new revision.
        page_ids: Optional selection; ``None`` rewrites every previewed page.

    Raises:
        PermissionDenied: If the performer may not edit.
    """
    require(performer, "edit")
    outcomes: list[ReplaceOutcome] = []
    for match in _selected_matches(preview, page_ids):
        if not match.replaceable:
            outcomes.append(
                ReplaceOutcome(
                    page_id=match.page_id,
                    title=match.title,
                    namespace=match.namespace,
                    status=STATUS_SKIPPED,
                    match_count=match.match_count,
                    message=match.skip_reason or SKIP_PERMISSION,
                )
            )
            continue
        outcomes.append(
            _replace_one(
                match=match,
                preview=preview,
                performer=performer,
                summary=summary,
                minor=minor,
                tags=tags,
            )
        )
    return ReplaceResult(
        search=preview.search,
        replacement=preview.replacement,
        namespace=preview.namespace,
        category=preview.category,
        regex=preview.regex,
        case_sensitive=preview.case_sensitive,
        limit=preview.limit,
        outcomes=tuple(outcomes),
    )


def _replace_one(
    *,
    match: ReplaceMatch,
    preview: ReplacePreview,
    performer,
    summary: str,
    minor: bool,
    tags: Sequence[str] | None,
) -> ReplaceOutcome:
    """Rewrite one previewed page and return its outcome.

    The previewed ``base_revid`` is authoritative: a page whose current revision
    moved on is reported as a conflict. Permission, protection, blocks, blacklists,
    hooks and tags are enforced again by ``edit_page()``.
    """
    try:
        page = (
            Page.objects.select_related("current_revision")
            .prefetch_related(_SLOT_PREFETCH)
            .get(pk=match.page_id)
        )
    except Page.DoesNotExist:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_FAILED,
            message="The page no longer exists",
        )

    if page.current_revision_id != match.base_revid:
        conflict = edit_conflict(base_revid=match.base_revid, page=page)
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_FAILED,
            message=conflict.message,
        )

    text = _main_text(page)
    if text is None:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_SKIPPED,
            message=SKIP_NO_REVISION,
        )

    pattern = _compile_pattern(
        search=preview.search,
        regex=preview.regex,
        case_sensitive=preview.case_sensitive,
    )
    try:
        new_text, page_matches = _rewritten_text(
            pattern=pattern,
            text=text,
            replacement=preview.replacement,
            regex=preview.regex,
        )
    except _TooManyMatches:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_SKIPPED,
            match_count=MAX_MATCHES_PER_PAGE + 1,
            message=SKIP_TOO_MANY,
        )
    except ContentValidationError as exc:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_FAILED,
            message=exc.message,
        )
    if not page_matches:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_SKIPPED,
            message=SKIP_NO_MATCH,
        )

    try:
        revision = edit_page(
            page_id=page.pk,
            author=performer,
            base_revid=match.base_revid,
            main=new_text,
            comment=summary,
            minor=minor,
            tags=tags,
        ).value
    except DomainError as exc:
        return ReplaceOutcome(
            page_id=match.page_id,
            title=match.title,
            namespace=match.namespace,
            status=STATUS_FAILED,
            match_count=len(page_matches),
            message=exc.message,
        )
    return ReplaceOutcome(
        page_id=match.page_id,
        title=match.title,
        namespace=match.namespace,
        status=STATUS_UPDATED,
        match_count=len(page_matches),
        revision_id=revision.pk,
    )


def replace_text(
    *,
    search: str,
    replacement: str = "",
    performer,
    namespace: int | None = None,
    category: str | None = None,
    regex: bool = False,
    case_sensitive: bool = False,
    limit: int | None = None,
    summary: str = "",
    minor: bool = False,
    tags: Sequence[str] | None = None,
    page_ids: Collection[int] | None = None,
) -> ReplaceResult:
    """Preview and immediately apply a replacement in one call.

    This is a convenience wrapper over :func:`preview_text` and
    :func:`apply_replacements` for callers that do not need to display the preview
    first. The UI calls the two steps separately so a dry run can write nothing.

    Raises:
        PermissionDenied: If the performer may not edit.
        ContentValidationError: If any search input is invalid.
    """
    preview = preview_text(
        search=search,
        replacement=replacement,
        performer=performer,
        namespace=namespace,
        category=category,
        regex=regex,
        case_sensitive=case_sensitive,
        limit=limit,
    )
    return apply_replacements(
        preview=preview,
        performer=performer,
        summary=summary,
        minor=minor,
        tags=tags,
        page_ids=page_ids,
    )


__all__ = [
    "DEFAULT_REPLACE_LIMIT",
    "MAX_MATCHES_PER_PAGE",
    "MAX_PATTERN_LENGTH",
    "MAX_REPLACE_LIMIT",
    "MAX_REPLACEMENT_LENGTH",
    "ReplaceMatch",
    "ReplaceOutcome",
    "ReplacePreview",
    "ReplaceResult",
    "SKIP_NO_MATCH",
    "SKIP_NO_REVISION",
    "SKIP_PERMISSION",
    "SKIP_TOO_MANY",
    "STATUS_FAILED",
    "STATUS_SKIPPED",
    "STATUS_UPDATED",
    "apply_replacements",
    "preview_text",
    "replace_text",
]
