"""Representative page image selection from parsed link facts.

PageImages parity is derived, not stored: a page's representative image is the
first file link in its current main-slot text that resolves to a live
``file.File``. This keeps the answer correct through edits, moves, aliases and
deletions without adding a model, a migration or a projection to keep in sync.

The lookup performs one parse of the current main slot and a constant number of
queries inside :func:`apps.file.services.names.resolve_file_names`, regardless of
how many file links the page contains.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.urls import reverse

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import InvalidTitle
from apps.core.namespaces import FILE
from apps.core.permissions import can
from apps.core.services.parser import parse_markdown_facts, parse_wikitext
from apps.core.services.revisions import get_revision_state
from apps.core.titles import normalize_title
from apps.file.services.names import resolve_file_names


@dataclass(frozen=True)
class PageImage:
    """A page's representative image and the URL that serves it.

    ``width`` and ``height`` come from the file record's optional metadata and are
    ``None`` for uploads made before Pillow-based extraction or with Pillow
    unavailable.
    """

    title: str
    url: str
    width: int | None = None
    height: int | None = None


def representative_image(page, user) -> PageImage | None:
    """Return ``page``'s representative image as seen by ``user``, or ``None``.

    Selection follows document order: the first ``File:``/``Image:`` link in the
    current main slot whose name resolves to an existing, non-deleted file wins.
    Names follow description-page aliases and redirects through
    :func:`resolve_file_names`, so a page linking an alias gets the real file.
    External/embedded links and links to missing or deleted files are skipped.

    A caller without read access to the page gets ``None`` rather than an image,
    so this helper never leaks file metadata for a suppressed or deleted page.
    Content models other than Markdown are parsed as wikitext, matching the
    renderer's own dispatch.
    """
    if page is None or not can(user, "read", page):
        return None
    revision = page.current_revision
    if revision is None:
        return None
    main = get_revision_state(revision).get(SlotRole.MAIN)
    if main is None:
        return None

    if main.content_model == ContentModel.MARKDOWN:
        raw_names = list(parse_markdown_facts(main.text).images)
    else:
        raw_names = list(parse_wikitext(main.text).images)
    if not raw_names:
        return None

    resolved = resolve_file_names(raw_names)
    if not resolved:
        return None
    for raw in raw_names:
        try:
            normalized = normalize_title(raw, FILE)
        except InvalidTitle:
            continue
        if normalized.namespace != FILE:
            continue
        file_record = resolved.get(normalized.key)
        if file_record is None or file_record.is_deleted:
            continue
        return PageImage(
            title=normalize_title(file_record.title, FILE).full_title,
            url=reverse("api-file-inline", kwargs={"file_id": file_record.pk}),
            width=file_record.width,
            height=file_record.height,
        )
    return None
