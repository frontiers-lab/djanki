"""Manual redirect management behind the native governance UI (issue #27).

A redirect is an ordinary page whose properties carry
``redirect.target_page_id``; the ``Page.redirect_target`` projection follows
from the revision write. These helpers create, retarget and remove such
pages through the normal create/edit services, so permission, protection,
blacklist, hook and rate-limit rules all apply exactly as for a hand edit.
"""

from __future__ import annotations

from apps.core.exceptions import ContentValidationError, PageNotFound
from apps.core.models.page import Page
from apps.core.models.title_binding import TitleBinding
from apps.core.services.content import copy_properties, default_properties
from apps.core.services.pages import create_page, edit_page
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.core.titles import NormalizedTitle, normalize_title


def _source_page(source_title: str) -> tuple[Page | None, NormalizedTitle]:
    """Return ``(page, normalized)`` for a source title without following it.

    Raises:
        ContentValidationError: If the title is only an alias of another
            page, because a redirect needs its own primary title.
    """
    normalized = normalize_title(source_title)
    binding = (
        TitleBinding.objects.select_related("page")
        .filter(
            namespace=normalized.namespace,
            normalized_title=normalized.key,
            released_at__isnull=True,
        )
        .first()
    )
    if binding is None or binding.page.is_deleted:
        return None, normalized
    if not binding.is_primary:
        raise ContentValidationError(
            "That title is an alias of another page and cannot be a redirect"
        )
    return binding.page, normalized


def set_manual_redirect(*, actor, source_title: str, target_title: str, reason: str = "") -> Page:
    """Create or retarget the manual redirect ``source_title`` → ``target_title``.

    The target must exist, must not itself be a redirect (chains are
    rejected so resolution stays one hop from a manual redirect) and must
    differ from the source. An existing source page keeps its content and
    properties; only the redirect property (and a ``#REDIRECT`` main text
    when the page is new) is written, as a new revision.
    """
    target_resolution = resolve_title(target_title)
    target = target_resolution.page
    if target_resolution.is_redirect:
        raise ContentValidationError("The target is itself a redirect; point at its target")
    source, normalized = _source_page(source_title)
    if source is not None and source.pk == target.pk:
        raise ContentValidationError("A page cannot redirect to itself")
    if normalized.key == target_resolution.canonical_binding.normalized_title and (
        normalized.namespace == target.namespace
    ):
        raise ContentValidationError("A page cannot redirect to itself")
    comment = reason or f"Redirect to {target_title}"
    if source is None:
        properties = default_properties(normalized.display)
        properties["redirect"] = {"target_page_id": target.pk}
        return create_page(
            title=normalized.display,
            main_content=f"#REDIRECT [[{target_title}]]",
            author=actor,
            properties=properties,
            namespace=normalized.namespace,
            comment=comment,
        ).value
    revision = source.current_revision
    if revision is None:
        raise PageNotFound(details={"page_id": source.pk})
    properties = copy_properties(get_revision_state(revision)["properties"].as_json())
    properties["redirect"] = {"target_page_id": target.pk}
    edit_page(
        page_id=source.pk,
        author=actor,
        base_revid=revision.pk,
        properties=properties,
        comment=comment,
    )
    source.refresh_from_db()
    return source


def remove_manual_redirect(*, actor, source_title: str, reason: str = "") -> Page:
    """Remove the redirect property from ``source_title``, keeping the page.

    The page stays as an ordinary page with its history; a main text that
    is only ``#REDIRECT`` markup is blanked in the same revision so the
    page does not keep claiming to redirect.
    """
    source, _normalized = _source_page(source_title)
    if source is None:
        raise PageNotFound(details={"title": source_title})
    if source.redirect_target_id is None:
        raise ContentValidationError("That page is not a redirect")
    revision = source.current_revision
    if revision is None:
        raise PageNotFound(details={"page_id": source.pk})
    state = get_revision_state(revision)
    properties = copy_properties(state["properties"].as_json())
    properties["redirect"] = None
    main = state["main"].text
    edit_page(
        page_id=source.pk,
        author=actor,
        base_revid=revision.pk,
        main="" if main.strip().upper().startswith("#REDIRECT") else None,
        properties=properties,
        comment=reason or "Remove redirect",
    )
    source.refresh_from_db()
    return source
