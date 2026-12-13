"""Nuke-style mass deletion of pages by title prefix (ADR 0043).

``nuke_preview`` finds every active primary title in one namespace whose
case-folded normalized title starts with a supplied prefix. ``nuke_delete`` runs
the same query and soft-deletes the deletable matches one by one through
:func:`apps.core.services.pages.delete_page`, so each page keeps its ordinary
``page.deleted`` operation-log row and its own transaction. A failure on one page
is reported and does not roll back pages that were already deleted.

The prefix is matched against :attr:`apps.core.models.title_binding.TitleBinding`
keys rather than stored display titles. Keys are NFC-normalized, space-folded and
case-folded, which makes matching case-insensitive on SQLite and PostgreSQL
alike. A page that is already deleted has no active title binding and therefore
never matches. Suppressed pages, pages protected against the performer's edit
level, and pages the performer may not delete are returned by a preview with a
``skip_reason`` and are never attempted.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Collection
from dataclasses import dataclass

from apps.core.constants import ProtectionLevel
from apps.core.exceptions import ContentValidationError, DomainError
from apps.core.hooks import dispatch_hook
from apps.core.models.page import Page
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import is_known_namespace
from apps.core.permissions import LEVEL_REQUIREMENTS, can, require
from apps.core.projections import cascading_protection_levels
from apps.core.services.pages import delete_page

DEFAULT_NUKE_LIMIT = 100
"""Matches considered by a preview or delete run when no limit is supplied."""

MAX_NUKE_LIMIT = 500
"""Hard upper bound for matches in one preview or delete run."""

SKIP_DELETED = "deleted"
"""The page is already soft-deleted."""

SKIP_SUPPRESSED = "suppressed"
"""The page or its current revision is suppressed."""

SKIP_NO_REVISION = "no_revision"
"""The page has no current revision to use as ``base_revid``."""

SKIP_PROTECTED = "protected"
"""The edit protection level exceeds the performer's group."""

SKIP_PERMISSION = "permission"
"""The performer fails the ordinary delete permission check."""

_LEVEL_PRIORITY: dict[str, int] = {
    ProtectionLevel.OPEN: 0,
    ProtectionLevel.AUTOCONFIRMED: 1,
    ProtectionLevel.SYSOP: 2,
}
"""Ordering used to select the strongest page protection level."""


@dataclass(frozen=True)
class NukeItem:
    """One page matched by a nuke preview."""

    page_id: int
    title: str
    namespace: int
    base_revid: int | None
    deletable: bool
    skip_reason: str | None = None


@dataclass(frozen=True)
class NukePreview:
    """Every page a prefix matched, without changing anything."""

    pattern: str
    namespace: int
    limit: int
    items: tuple[NukeItem, ...]
    truncated: bool

    @property
    def deletable_count(self) -> int:
        """Return how many matched pages the performer may delete."""
        return sum(1 for item in self.items if item.deletable)


@dataclass(frozen=True)
class NukeDeletion:
    """The outcome of one page in a nuke delete run."""

    page_id: int
    title: str
    namespace: int
    deleted: bool
    reason: str = ""


@dataclass(frozen=True)
class NukeResult:
    """The per-page outcome of a nuke delete run."""

    pattern: str
    namespace: int
    limit: int
    items: tuple[NukeDeletion, ...]

    @property
    def deleted_count(self) -> int:
        """Return the number of pages deleted successfully."""
        return sum(1 for item in self.items if item.deleted)

    @property
    def failed_count(self) -> int:
        """Return the number of pages that were attempted and failed."""
        return sum(1 for item in self.items if not item.deleted)


def _validated_prefix(pattern: str) -> str:
    """Return the case-folded prefix used to match binding keys.

    Underscores become spaces because titles treat them interchangeably, NFC
    normalization matches the title service, and runs of whitespace collapse just
    as they do in ``normalize_title()``.

    Raises:
        ContentValidationError: If the prefix is blank or not a string.
    """
    if not isinstance(pattern, str) or not pattern.strip():
        raise ContentValidationError("A title prefix is required")
    normalized = unicodedata.normalize("NFC", pattern).replace("_", " ")
    normalized = " ".join(normalized.split())
    if not normalized:
        raise ContentValidationError("A title prefix is required")
    return normalized.casefold()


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


def _validated_limit(limit: int | None) -> int:
    """Return a limit clamped to ``1..MAX_NUKE_LIMIT``, defaulting to 100.

    Raises:
        ContentValidationError: If the supplied value is not an integer.
    """
    if limit is None:
        return DEFAULT_NUKE_LIMIT
    if isinstance(limit, bool):
        raise ContentValidationError("Limit must be an integer")
    try:
        value = int(limit)
    except (TypeError, ValueError) as exc:
        raise ContentValidationError("Limit must be an integer") from exc
    return max(1, min(value, MAX_NUKE_LIMIT))


def _meets_level(user, level: str) -> bool:
    """Return whether ``user`` satisfies a protection level's group requirement."""
    requirement = LEVEL_REQUIREMENTS.get(level)
    if requirement is None:
        return True
    kind, name = requirement
    if kind != "group":
        return True
    if getattr(user, "is_superuser", False):
        return True
    if not getattr(user, "is_authenticated", False):
        return False
    return bool(user.groups.filter(name=name).exists())


def _edit_protection_denies(user, page: Page) -> bool:
    """Return whether the page's effective edit protection exceeds ``user``."""
    levels = (page.protection_level("edit"), *cascading_protection_levels(page, "edit"))
    highest = max(levels, key=lambda level: _LEVEL_PRIORITY.get(level, 0))
    return not _meets_level(user, highest)


def _skip_reason(user, page: Page) -> str | None:
    """Return why ``page`` must be skipped, or ``None`` when it is deletable."""
    if page.is_deleted:
        return SKIP_DELETED
    if page.is_suppressed:
        return SKIP_SUPPRESSED
    revision = page.current_revision
    if page.current_revision_id is None or revision is None:
        return SKIP_NO_REVISION
    if revision.suppressed:
        return SKIP_SUPPRESSED
    if _edit_protection_denies(user, page):
        return SKIP_PROTECTED
    if not can(user, "delete", page):
        return SKIP_PERMISSION
    return None


def _matching_bindings(namespace: int, prefix: str, limit: int) -> tuple[list[TitleBinding], bool]:
    """Return the newest matching primary bindings and whether more exist.

    The query fetches one extra row so truncation is detected without a separate
    count query. Newest pages come first, matching MediaWiki Nuke's ordering.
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


def nuke_preview(
    *,
    pattern: str,
    namespace: int,
    limit: int | None = None,
    performer,
) -> NukePreview:
    """Match active primary titles by prefix without deleting anything.

    ``pattern`` is a case-insensitive prefix over normalized title keys. Only
    primary titles in ``namespace`` are considered. The performer must hold the
    global delete permission; individual pages they cannot delete (suppressed,
    protected above their level, blocked by a partial restriction, or in the
    MediaWiki namespace without ``core.edit_interface``) are included with
    ``deletable=False`` and a ``skip_reason`` so a caller can explain the skip.

    ``limit`` defaults to 100 and is clamped to 1–500. When more pages match, the
    newest ``limit`` rows are returned and ``truncated`` is true.
    """
    require(performer, "delete")
    prefix = _validated_prefix(pattern)
    namespace_value = _validated_namespace(namespace)
    limit_value = _validated_limit(limit)

    bindings, truncated = _matching_bindings(namespace_value, prefix, limit_value)
    items = []
    for binding in bindings:
        page = binding.page
        reason = _skip_reason(performer, page)
        items.append(
            NukeItem(
                page_id=page.pk,
                title=binding.display_title,
                namespace=binding.namespace,
                base_revid=page.current_revision_id,
                deletable=reason is None,
                skip_reason=reason,
            )
        )
    return NukePreview(
        pattern=pattern,
        namespace=namespace_value,
        limit=limit_value,
        items=tuple(items),
        truncated=truncated,
    )


def _selected_items(
    preview: NukePreview,
    page_ids: Collection[int] | None,
) -> list[NukeItem]:
    """Return the preview items a caller selected, preserving preview order.

    ``None`` selects every previewed page (including skipped rows, which are
    reported rather than attempted). An explicit collection intersects with the
    preview; ids that are not previewed are ignored.
    """
    if page_ids is None:
        return list(preview.items)
    wanted = {int(page_id) for page_id in page_ids}
    return [item for item in preview.items if item.page_id in wanted]


def _record_summary(
    *,
    performer,
    pattern: str,
    namespace: int,
    result: NukeResult,
) -> None:
    """Write one ``page.nuked`` operation-log summary for a batch that deleted rows.

    The summary carries counts and the requested prefix only. It deliberately
    omits page titles and ids so readers without the deleted-content right cannot
    learn what the batch contained. Individual ``page.deleted`` rows written by
    ``delete_page`` remain the authoritative per-page audit trail.
    """
    if result.deleted_count == 0:
        return
    dispatch_hook(
        "operation",
        event="page.nuked",
        target_type="batch",
        target_id=None,
        actor=performer,
        target_title=pattern,
        reason="",
        details={
            "namespace": namespace,
            "pattern": pattern,
            "matched": len(result.items),
            "deleted": result.deleted_count,
            "failed": result.failed_count,
        },
    )


def nuke_delete(
    *,
    pattern: str,
    namespace: int,
    limit: int | None = None,
    performer,
    reason: str = "",
    page_ids: Collection[int] | None = None,
) -> NukeResult:
    """Soft-delete every selected page matching a title prefix.

    Each page is deleted by :func:`apps.core.services.pages.delete_page` with its
    current revision as ``base_revid``, so the normal permission, protection,
    hook and operation-log path applies. Each call has its own transaction: an
    expected domain failure (a stale revision, a newly protected page, a hook
    veto, or a newly denied permission) is recorded for that page and the run
    continues with the remaining pages.

    ``page_ids`` narrows the operation to a caller's selection; ``None`` attempts
    every deletable previewed page. Skipped preview items are reported with their
    skip reason. A single ``page.nuked`` summary is recorded after the run when at
    least one page was deleted.
    """
    require(performer, "delete")
    preview = nuke_preview(
        pattern=pattern,
        namespace=namespace,
        limit=limit,
        performer=performer,
    )

    outcomes: list[NukeDeletion] = []
    for item in _selected_items(preview, page_ids):
        if not item.deletable:
            outcomes.append(
                NukeDeletion(
                    page_id=item.page_id,
                    title=item.title,
                    namespace=item.namespace,
                    deleted=False,
                    reason=item.skip_reason or SKIP_PERMISSION,
                )
            )
            continue
        try:
            delete_page(
                page_id=item.page_id,
                author=performer,
                base_revid=item.base_revid if item.base_revid is not None else 0,
                reason=reason,
            )
        except DomainError as exc:
            outcomes.append(
                NukeDeletion(
                    page_id=item.page_id,
                    title=item.title,
                    namespace=item.namespace,
                    deleted=False,
                    reason=str(exc),
                )
            )
        else:
            outcomes.append(
                NukeDeletion(
                    page_id=item.page_id,
                    title=item.title,
                    namespace=item.namespace,
                    deleted=True,
                )
            )

    result = NukeResult(
        pattern=pattern,
        namespace=preview.namespace,
        limit=preview.limit,
        items=tuple(outcomes),
    )
    _record_summary(
        performer=performer,
        pattern=pattern,
        namespace=preview.namespace,
        result=result,
    )
    return result
