"""File, template and category report listings."""

from __future__ import annotations

from django.db.models import Count, Exists, Min, OuterRef, Q, Sum

from apps.core.exceptions import InvalidTitle
from apps.core.models.page import Page
from apps.core.namespaces import CATEGORY, FILE, TEMPLATE
from apps.core.models.title_binding import TitleBinding
from apps.core.selectors import active_primary_bindings_prefetch
from apps.core.titles import normalize_title
from apps.file.models import File, FileUsageBinding
from apps.property.models.category import CategoryBinding
from apps.special.services.cells import (
    datetime_cell,
    number_cell,
    text_cell,
    title_cell,
)
from apps.special.services.listings import Column, Listing, Param
from apps.special.services.visibility import apply_visibility
from apps.template.models import TemplateBinding


def file_key(title: str) -> str | None:
    """Return a file title's normalization key, or ``None`` when invalid."""
    try:
        return normalize_title(title, FILE).key
    except InvalidTitle:
        return None


def _file_cell(file: File) -> dict[str, str]:
    """Return a cell linking to a file description page."""
    return title_cell(FILE, file.title)


def _visible_page_ids(user):
    """Return the ids of pages the caller may see."""
    return apply_visibility(user, Page.objects.filter(is_deleted=False)).values("pk")


def _unused_files(request, params):
    """Return active files with no active usage binding."""
    used = set(
        FileUsageBinding.objects.filter(
            namespace=FILE,
            released_at__isnull=True,
            page_id__in=_visible_page_ids(request.user),
        ).values_list("normalized_title", flat=True)
    )
    return [
        file
        for file in File.objects.filter(is_deleted=False).order_by("title", "pk")
        if file_key(file.title) not in used
    ]


UNUSED_FILES = Listing(
    slug="unused-files",
    title="Unused files",
    description="Files that no page currently uses.",
    section="files",
    columns=(Column("title", "File", "file"), Column("size", "Bytes", "number")),
    source=_unused_files,
    row=lambda file, user: [_file_cell(file), number_cell(file.size)],
    empty_message="Every file is in use.",
)

FILES = Listing(
    slug="files",
    title="Files",
    description="All active files.",
    section="files",
    columns=(
        Column("title", "File", "file"),
        Column("mime", "MIME type", "text"),
        Column("size", "Bytes", "number"),
    ),
    source=lambda request, params: File.objects.filter(is_deleted=False).order_by("title", "pk"),
    row=lambda file, user: [
        _file_cell(file),
        text_cell(file.mime_type or "—"),
        number_cell(file.size),
    ],
)

NEW_FILES = Listing(
    slug="new-files",
    title="New files",
    description="Newest uploaded files.",
    section="files",
    columns=(Column("title", "File", "file"), Column("created", "Uploaded", "datetime")),
    source=lambda request, params: File.objects.filter(is_deleted=False).order_by(
        "-created_at", "-pk"
    ),
    row=lambda file, user: [_file_cell(file), datetime_cell(file.created_at)],
)


def _uncategorized_files(request, params):
    """Return active files whose description page has no active category."""
    categorized_page_ids = CategoryBinding.objects.filter(
        released_at__isnull=True,
        page__namespace=FILE,
    ).values_list("page_id", flat=True)
    categorized_keys = set(
        TitleBinding.objects.filter(
            page_id__in=categorized_page_ids,
            is_primary=True,
            released_at__isnull=True,
        ).values_list("normalized_title", flat=True)
    )
    return [
        file
        for file in File.objects.filter(is_deleted=False).order_by("title", "pk")
        if file_key(file.title) not in categorized_keys
    ]


UNCATEGORIZED_FILES = Listing(
    slug="uncategorized-files",
    title="Uncategorized files",
    description="Files whose description page has no category.",
    section="files",
    columns=(Column("title", "File", "file"),),
    source=_uncategorized_files,
    row=lambda file, user: [_file_cell(file)],
    empty_message="Every file has a category.",
)


def _duplicate_groups(request, params):
    """Return SHA-1 groups that contain more than one active file."""
    return (
        File.objects.filter(is_deleted=False)
        .values("sha1")
        .annotate(total=Count("id"))
        .filter(total__gt=1)
        .order_by("-total", "sha1")
    )


def _attach_duplicate_titles(request, groups):
    """Load only the titles for the current page of duplicate groups."""
    by_hash: dict[str, list[str]] = {group["sha1"]: [] for group in groups}
    titles = (
        File.objects.filter(is_deleted=False, sha1__in=by_hash)
        .order_by("title")
        .values_list("sha1", "title")
    )
    for sha1, title in titles:
        by_hash[sha1].append(title)
    for group in groups:
        group["titles"] = by_hash[group["sha1"]]


DUPLICATE_FILES = Listing(
    slug="duplicate-files",
    title="Duplicate files",
    description="Files that share content with another file.",
    section="files",
    columns=(
        Column("sha1", "SHA-1", "text"),
        Column("count", "Files", "number"),
        Column("names", "Names", "text"),
    ),
    source=_duplicate_groups,
    decorate=_attach_duplicate_titles,
    row=lambda group, user: [
        text_cell(group["sha1"]),
        number_cell(group["total"]),
        text_cell(", ".join(group["titles"])),
    ],
    empty_message="No duplicate files.",
)

MEDIA_STATISTICS = Listing(
    slug="media-statistics",
    title="Media statistics",
    description="File counts and bytes grouped by MIME type.",
    section="files",
    columns=(
        Column("mime", "MIME type", "text"),
        Column("count", "Files", "number"),
        Column("bytes", "Bytes", "number"),
    ),
    source=lambda request, params: (
        File.objects.filter(is_deleted=False)
        .values("mime_type")
        .annotate(total=Count("id"), bytes=Sum("size"))
        .order_by("-total", "mime_type")
    ),
    row=lambda group, user: [
        text_cell(group["mime_type"] or "unknown"),
        number_cell(group["total"]),
        number_cell(group["bytes"] or 0),
    ],
)

MIME_SEARCH = Listing(
    slug="mime-search",
    title="MIME search",
    description="Files whose MIME type contains the query.",
    section="files",
    columns=(Column("title", "File", "file"), Column("mime", "MIME type", "text")),
    source=lambda request, params: (
        File.objects.filter(
            is_deleted=False,
            mime_type__icontains=params.get("mime", ""),
        ).order_by("title", "pk")
        if params.get("mime")
        else File.objects.none()
    ),
    row=lambda file, user: [_file_cell(file), text_cell(file.mime_type or "—")],
    params=(Param("mime", "MIME type"),),
)

MOST_LINKED_FILES = Listing(
    slug="most-linked-files",
    title="Most linked files",
    description="Files with the most active uses.",
    section="files",
    columns=(Column("title", "File", "file"), Column("uses", "Uses", "number")),
    source=lambda request, params: _most_linked_files(request.user),
    row=lambda row, user: [
        _file_cell(row["file"]) if row["file"] else text_cell(row["key"]),
        number_cell(row["uses"]),
    ],
)


def _most_linked_files(user) -> list[dict]:
    """Return visible active file-usage counts mapped to file records."""
    files_by_key = {file_key(file.title): file for file in File.objects.filter(is_deleted=False)}
    usage = (
        FileUsageBinding.objects.filter(
            namespace=FILE,
            released_at__isnull=True,
            page_id__in=_visible_page_ids(user),
        )
        .values("normalized_title")
        .annotate(uses=Count("id"))
        .order_by("-uses", "normalized_title")
    )
    return [
        {
            "key": row["normalized_title"],
            "uses": row["uses"],
            "file": files_by_key.get(row["normalized_title"]),
        }
        for row in usage
    ]


UNUSED_TEMPLATES = Listing(
    slug="unused-templates",
    title="Unused templates",
    description="Template pages that no page transcludes.",
    section="files",
    columns=(Column("title", "Template", "page"),),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            Page.objects.filter(namespace=TEMPLATE, is_deleted=False),
        )
        .exclude(
            pk__in=TemplateBinding.objects.filter(
                source_page_id__in=_visible_page_ids(request.user)
            ).values("template_page_id")
        )
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    ),
    row=lambda page, user: [title_cell(TEMPLATE, page.primary_title or f"Page {page.pk}")],
)

MOST_TRANSCLUSIONS = Listing(
    slug="most-transclusions",
    title="Most transcluded templates",
    description="Template pages by active transclusion count.",
    section="files",
    columns=(Column("title", "Template", "page"), Column("uses", "Transclusions", "number")),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            Page.objects.filter(namespace=TEMPLATE, is_deleted=False),
        )
        .annotate(
            uses=Count(
                "transcluded_from",
                filter=Q(transcluded_from__source_page_id__in=_visible_page_ids(request.user)),
            )
        )
        .filter(uses__gt=0)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("-uses", "pk")
    ),
    row=lambda page, user: [
        title_cell(TEMPLATE, page.primary_title or f"Page {page.pk}"),
        number_cell(page.uses),
    ],
)

UNUSED_CATEGORIES = Listing(
    slug="unused-categories",
    title="Unused categories",
    description="Category pages with no active members.",
    section="files",
    columns=(Column("title", "Category", "page"),),
    source=lambda request, params: _unused_categories(request.user),
    row=lambda page, user: [title_cell(CATEGORY, page.primary_title or f"Page {page.pk}")],
)


def _unused_categories(user) -> list[Page]:
    """Return visible live category pages whose key has no active member."""
    used = set(
        CategoryBinding.objects.filter(
            namespace=CATEGORY,
            released_at__isnull=True,
            page_id__in=_visible_page_ids(user),
        ).values_list("normalized_title", flat=True)
    )
    pages = (
        apply_visibility(
            user,
            Page.objects.filter(namespace=CATEGORY, is_deleted=False),
        )
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    )
    return [page for page in pages if page.canonical_title_key not in used]


def _uncategorized_namespace_pages(user, namespace: int):
    """Return visible live pages in ``namespace`` with no active category."""
    return (
        apply_visibility(
            user,
            Page.objects.filter(namespace=namespace, is_deleted=False),
        )
        .annotate(
            has_category=Exists(
                CategoryBinding.objects.filter(
                    page=OuterRef("pk"),
                    released_at__isnull=True,
                )
            )
        )
        .filter(has_category=False)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    )


UNCATEGORIZED_CATEGORIES = Listing(
    slug="uncategorized-categories",
    title="Uncategorized categories",
    description="Category pages that are not members of a parent category.",
    section="maintenance",
    columns=(Column("title", "Category", "page"),),
    source=lambda request, params: _uncategorized_namespace_pages(request.user, CATEGORY),
    row=lambda page, user: [title_cell(CATEGORY, page.primary_title or f"Page {page.pk}")],
    empty_message="Every category has a parent category.",
)

UNCATEGORIZED_TEMPLATES = Listing(
    slug="uncategorized-templates",
    title="Uncategorized templates",
    description="Template pages that have no category.",
    section="maintenance",
    columns=(Column("title", "Template", "page"),),
    source=lambda request, params: _uncategorized_namespace_pages(request.user, TEMPLATE),
    row=lambda page, user: [title_cell(TEMPLATE, page.primary_title or f"Page {page.pk}")],
    empty_message="Every template has a category.",
)

UNCATEGORIZED_IMAGES = Listing(
    slug="uncategorized-images",
    title="Uncategorized images",
    description="Image files whose description page has no category.",
    section="maintenance",
    columns=(Column("title", "File", "file"),),
    source=_uncategorized_files,
    row=lambda file, user: [_file_cell(file)],
    empty_message="Every image has a category.",
)


def _tracking_categories(request, params):
    """Return server-managed tracking categories and visible member counts."""
    return (
        CategoryBinding.objects.filter(
            is_tracking=True,
            released_at__isnull=True,
            page_id__in=_visible_page_ids(request.user),
        )
        .values("namespace", "normalized_title")
        .annotate(
            total=Count("page", distinct=True),
            display=Min("display_title"),
        )
        .order_by("-total", "normalized_title")
    )


TRACKING_CATEGORIES = Listing(
    slug="tracking-categories",
    title="Tracking categories",
    description="Server-managed tracking categories and how many pages they affect.",
    section="pages",
    columns=(
        Column("title", "Category", "title"),
        Column("members", "Members", "number"),
    ),
    source=_tracking_categories,
    row=lambda row, user: [
        title_cell(row["namespace"], row["display"]),
        number_cell(row["total"]),
    ],
    empty_message="No tracking categories are in use.",
)


CATALOG: dict[str, Listing] = {
    listing.slug: listing
    for listing in (
        FILES,
        NEW_FILES,
        UNUSED_FILES,
        UNCATEGORIZED_FILES,
        DUPLICATE_FILES,
        MEDIA_STATISTICS,
        MIME_SEARCH,
        MOST_LINKED_FILES,
        UNUSED_TEMPLATES,
        MOST_TRANSCLUSIONS,
        UNUSED_CATEGORIES,
        UNCATEGORIZED_CATEGORIES,
        UNCATEGORIZED_TEMPLATES,
        UNCATEGORIZED_IMAGES,
        TRACKING_CATEGORIES,
    )
}
"""Listings owned by this module, keyed by route slug."""
