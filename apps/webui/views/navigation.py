"""Browser-facing history, revision, recent-changes and search routes."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotAllowed,
    HttpResponsePermanentRedirect,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import (
    DomainError,
    EditConflict,
    InvalidRevisionSlug,
    InvalidTitle,
    PageNotFound,
    PermissionDenied as CorePermissionDenied,
    RedirectLoop,
    RevisionNotFound,
)
from apps.core.models.revision import Revision
from apps.core.models.slot import RevisionSlot
from apps.core.namespaces import (
    CATEGORY,
    FILE,
    is_known_namespace,
    namespace_name,
    namespaces_info,
)
from apps.core.permissions import can, can_review_suppressed
from apps.core.selectors import (
    active_primary_bindings_prefetch,
    annotate_byte_change,
    page_history,
    revision_tags_prefetch,
)
from apps.core.services.interwiki import interwiki_render_map
from apps.core.services.links import existing_render_titles
from apps.core.services.pages import suppress_revision
from apps.core.services.parser import render_markdown_text, render_wikitext
from apps.core.services.patrol import patrol_revision
from apps.core.services.revisions import get_revision_state, resolve_revision
from apps.core.services.rollback import rollback_page
from apps.core.services.tags import revision_tag_names
from apps.core.titles import normalize_title
from apps.core.services.titles import resolve_title
from apps.echo.services.thanks import thanked_revision_ids
from apps.file.services.files import render_file_maps
from apps.user.models import WikiUser
from apps.user.exceptions import InvalidPreferences, InvalidWatchExpiry, WatchNotFound
from apps.user.services.preferences import (
    delete_recent_changes_bookmark,
    get_recent_changes_bookmark,
    list_recent_changes_bookmarks,
    recent_changes_defaults,
    save_recent_changes_bookmark,
    touch_recent_changes_visit,
    touch_watchlist_visit,
    watchlist_defaults,
)
from apps.user.services.watchlist import (
    RawWatchlistResult,
    clear_watchlist,
    edit_raw_watchlist,
    set_watchlist_expiry,
    watch_linked_pages,
    watchlist_entries,
    watchlist_pages,
)
from apps.interface.services.messages import ui
from apps.webui.links import wiki_edit_url, wiki_history_url
from apps.webui.watch_expiry import expiry_from_request
from apps.property.selectors import category_members
from apps.search.services.highlight import highlight
from apps.search.services.index import (
    SearchSuggestion,
    remote_search_documents,
    search_documents,
    search_snippet,
    search_suggestions,
)
from apps.special.services.catalog.logs import LOG_TYPE_ORDER, LOG_TYPES, details_text
from apps.special.services.operations import LOG_TYPE_EVENTS
from apps.special.services.recent_changes import (
    InvalidRecentChangesFilter,
    RecentChangeGroup,
    RecentChangeRow,
    RecentChangesFilters,
    RecentChangesGroupPage,
    RecentChangesPage,
    group_recent_changes,
    merge_recent_changes,
    parse_recent_changes_timestamp,
    recent_changes_max_age_days,
)
from apps.template.services.transclusion import expand_templates
from common.hooks import apply_filters
from common.zh_variant import convert_html, convert_markup, variant_for_request


def home_view(request) -> HttpResponse:
    """Redirect the site root to the wiki's configured main page.

    The title comes from ``Djanki:Mainpage`` (or a legacy ``MediaWiki:Mainpage``
    page, falling back to "Main Page"),
    so a site changes its home by editing an interface page rather than by
    editing code. The page itself owns the content, history and edit actions.
    """
    raw_title = ui("Mainpage", "Main Page").strip().splitlines()[0].strip()
    try:
        normalized = normalize_title(raw_title or "Main Page")
    except InvalidTitle:
        normalized = normalize_title("Main Page")
    return HttpResponseRedirect(
        reverse(
            "wiki-page",
            kwargs={"title": _full_title(normalized.namespace, normalized.display)},
        )
    )


def history_view(request, title: str) -> HttpResponse:
    """List a page's revisions, newest first, hiding suppressed ones from readers."""
    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc

    page = resolution.page
    if not can(request.user, "read", page):
        raise Http404

    canonical_title = _full_title(
        resolution.canonical_binding.namespace,
        resolution.canonical_binding.display_title,
    )
    if resolution.is_alias or resolution.is_redirect:
        return HttpResponsePermanentRedirect(wiki_history_url(canonical_title))

    revisions = annotate_byte_change(page_history(page))
    if not can_review_suppressed(request.user):
        revisions = revisions.filter(suppressed=False)
    page_obj = Paginator(revisions, 50).get_page(request.GET.get("page"))
    rollback_allowed = can(request.user, "rollback", page) and can(request.user, "edit", page)
    suppress_allowed = can(request.user, "suppress", page)
    viewer_id = getattr(request.user, "pk", None)
    thanked = thanked_revision_ids(request.user, [row.pk for row in page_obj])
    rows = [
        {
            "revision": revision,
            "revision_url": reverse("wiki-revision", kwargs={"lookup": revision.pk}),
            "tags": revision_tag_names(revision),
            "main_size": revision.main_size or 0,
            "byte_change": revision.byte_change or 0,
            "byte_change_label": _signed_byte_change(
                revision.byte_change or 0,
                parent_absent=revision.parent_revision_id is None,
            ),
            "is_new": revision.parent_revision_id is None,
            "can_rollback": (
                rollback_allowed
                and revision.pk == page.current_revision_id
                and revision.author_id is not None
            ),
            "rollback_user": revision.author.username if revision.author_id else "",
            "can_suppress": suppress_allowed,
            "can_patrol": can(request.user, "patrol"),
            "suppress_value": "false" if revision.suppressed else "true",
            "can_delete_revision": can(request.user, "delete", page),
            "deleted_value": "false" if revision.deleted else "true",
            "can_apply_tags": can(request.user, "apply_change_tags"),
            "can_thank": bool(
                request.user.is_authenticated
                and revision.author_id is not None
                and revision.author_id != viewer_id
                and not revision.suppressed
            ),
            "thanked": revision.pk in thanked,
            "thank_url": reverse(
                "wiki-thank-revision",
                kwargs={"revision_id": revision.pk},
            ),
        }
        for revision in page_obj
    ]
    return render(
        request,
        "webui/history.html",
        {"title": canonical_title, "page": page, "rows": rows, "page_obj": page_obj},
    )


def revision_view(request, lookup: str) -> HttpResponse:
    """Render one revision permalink with its metadata and rendered main slot."""
    try:
        revision = resolve_revision(lookup)
    except (InvalidRevisionSlug, RevisionNotFound) as exc:
        raise Http404 from exc

    page = revision.page
    if not can(request.user, "read", page):
        raise Http404
    if revision.suppressed and not can_review_suppressed(request.user):
        raise Http404

    state = get_revision_state(revision)
    page_title = page.primary_title or f"Page {page.pk}"
    main_slot = state[SlotRole.MAIN]
    parent_size = 0
    if revision.parent_revision_id is not None:
        parent_size = (
            RevisionSlot.objects.filter(
                revision_id=revision.parent_revision_id,
                role=SlotRole.MAIN,
            )
            .values_list("content__size", flat=True)
            .first()
            or 0
        )
    byte_change = main_slot.size - parent_size
    main_text = expand_templates(
        main_slot.text,
        user=request.user,
        context_title=_full_title(page.namespace, page_title),
    )
    file_maps = render_file_maps(main_text)
    variant = variant_for_request(request)
    main_text = convert_markup(main_text, variant)
    content = (
        render_markdown_text(
            main_text,
            image_map=file_maps.images,
            interwiki_map=interwiki_render_map(),
            existing_titles=existing_render_titles(main_text),
            thumbnail_map=file_maps.thumbnails,
            media_map=file_maps.media,
        )
        if main_slot.content_model == ContentModel.MARKDOWN
        else render_wikitext(
            main_text,
            image_map=file_maps.images,
            thumbnail_map=file_maps.thumbnails,
            media_map=file_maps.media,
            interwiki_map=interwiki_render_map(),
            existing_titles=existing_render_titles(main_text),
        )
    )
    content = str(
        apply_filters(
            "render.html",
            content,
            page=page,
            content_model=main_slot.content_model,
        )
    )
    content = convert_html(content, variant)
    page_title = page.primary_title or f"Page {page.pk}"
    viewer_id = getattr(request.user, "pk", None)
    can_thank = bool(
        request.user.is_authenticated
        and revision.author_id is not None
        and revision.author_id != viewer_id
        and not revision.suppressed
    )
    already_thanked = can_thank and bool(thanked_revision_ids(request.user, [revision.pk]))
    return render(
        request,
        "webui/revision.html",
        {
            "title": page_title,
            "revision": revision,
            "content": content,
            "media_map": file_maps.viewer,
            "page_url": _page_url(page),
            "history_url": wiki_history_url(_full_title(page.namespace, page_title)),
            "main_size": main_slot.size,
            "byte_change": byte_change,
            "byte_change_label": _signed_byte_change(
                byte_change,
                parent_absent=revision.parent_revision_id is None,
            ),
            "can_suppress": can(request.user, "suppress", page),
            "can_patrol": can(request.user, "patrol"),
            "suppress_value": "false" if revision.suppressed else "true",
            "can_thank": can_thank,
            "already_thanked": already_thanked,
            "thank_url": reverse("wiki-thank-revision", kwargs={"revision_id": revision.pk}),
        },
    )


def _int_param(request, name: str, default: int, minimum: int, maximum: int) -> int:
    """Return a bounded integer query parameter, or the bounded ``default``."""
    raw = request.GET.get(name)
    if raw is None or raw == "":
        return max(minimum, min(default, maximum))
    try:
        value = int(raw)
    except ValueError:
        return max(minimum, min(default, maximum))
    return max(minimum, min(value, maximum))


def _flag_param(request, name: str, default: bool) -> bool:
    """Read a MediaWiki-style boolean flag (``0``/``false`` turns it off)."""
    if name not in request.GET:
        return default
    return request.GET.get(name, "").strip().lower() not in {"0", "false", "no", "off", ""}


def _active_tag_names() -> list[str]:
    """Return active change-tag names for filter datalists."""
    from apps.core.models.tag import ChangeTag

    return list(
        ChangeTag.objects.filter(active=True).order_by("name").values_list("name", flat=True)[:200]
    )


def _namespace_ids(request) -> list[int]:
    """Parse one or more namespace ids separated by commas or semicolons."""
    values = request.GET.getlist("namespace")
    return sorted(
        {int(part) for raw in values for part in re.split(r"[;,]", raw) if part.strip().isdigit()}
    )


def _signed_byte_change(byte_change: int, *, parent_absent: bool = False) -> str:
    """Return a display label for a revision's byte delta.

    A parentless first revision is labelled ``new`` because its whole size is
    the change; every other row keeps an explicit sign so growth and shrinkage
    are distinguishable at a glance.
    """
    if parent_absent:
        return gettext("new")
    return f"+{byte_change}" if byte_change >= 0 else str(byte_change)


def _revision_rows(
    revisions,
    *,
    can_rollback: bool = False,
    can_patrol: bool = False,
    viewer=None,
    thanked_ids: frozenset[int] = frozenset(),
) -> list[dict]:
    """Build recent-changes rows with page, diff, history and author links.

    ``can_rollback`` reflects the caller's global rollback right; a row offers the
    action only when that revision is the page's current revision and was made by
    an account. ``can_patrol`` is the global patrol right and hides the action on
    revisions that are already patrolled. Page-level protection is enforced by the
    rollback view itself. ``viewer`` and ``thanked_ids`` decide whether the row
    offers the thanks action.
    """
    viewer_id = getattr(viewer, "pk", None)
    viewer_authenticated = bool(getattr(viewer, "is_authenticated", False))
    rows: list[dict] = []
    for revision in revisions:
        page = revision.page
        title = page.primary_title or ""
        page_url = _page_url(page) if title else None
        author_name = revision.author_name or revision.author_ip or ""
        author = getattr(revision, "author", None)
        rows.append(
            {
                "revision": revision,
                "page_url": page_url,
                "page_title": title or f"Page {page.pk}",
                "revision_url": reverse("wiki-revision", kwargs={"lookup": revision.pk}),
                "diff_url": f"{page_url}?diff=prev&oldid={revision.pk}" if page_url else None,
                "history_url": (
                    wiki_history_url(_full_title(page.namespace, title)) if title else None
                ),
                "rollback_title": _full_title(page.namespace, title) if title else None,
                "author_name": author_name,
                "author_is_ip": bool(revision.author_ip and not revision.author_id),
                "byte_change": getattr(revision, "byte_change", 0),
                "is_new": revision.parent_revision_id is None,
                "watched": bool(getattr(revision, "watched", False)),
                "tags": revision_tag_names(revision),
                "patrolled": revision.patrolled,
                "can_rollback": (
                    can_rollback
                    and bool(title)
                    and revision.pk == page.current_revision_id
                    and revision.author_id is not None
                ),
                "can_patrol": can_patrol,
                "rollback_user": author.username if author is not None else "",
                "can_thank": bool(
                    viewer_authenticated
                    and revision.author_id is not None
                    and revision.author_id != viewer_id
                    and not revision.suppressed
                ),
                "thanked": revision.pk in thanked_ids,
                "thank_url": reverse(
                    "wiki-thank-revision",
                    kwargs={"revision_id": revision.pk},
                ),
            }
        )
    return rows


def _title_url(namespace: int, title: str) -> str | None:
    """Return the canonical page URL for a display title, or ``None``."""
    if not title:
        return None
    return reverse("wiki-page", kwargs={"title": _full_title(namespace, title)})


def _log_target_url(row: RecentChangeRow) -> str | None:
    """Return the target link for one log row, hiding redacted targets."""
    title = row.target_title
    if not title or title == "(hidden)":
        return None
    if row.target_type in {"page", "file"}:
        return _title_url(row.namespace, title)
    if row.target_type == "revision" and row.target_id is not None:
        return reverse("wiki-revision", kwargs={"lookup": row.target_id})
    if row.target_type == "user":
        return reverse("wiki-contributions", kwargs={"username": title})
    return None


def _revision_row_dict(
    row: RecentChangeRow,
    *,
    can_rollback: bool,
    viewer=None,
    thanked_ids: frozenset[int] = frozenset(),
) -> dict:
    """Return one revision row as the recent-changes template expects it."""
    page_url = _title_url(row.namespace, row.title)
    revision_id = row.revision_id or 0
    viewer_name = getattr(viewer, "get_username", lambda: "")()
    viewer_authenticated = bool(getattr(viewer, "is_authenticated", False))
    return {
        "kind": row.kind,
        "timestamp": row.timestamp,
        "namespace": row.namespace,
        "revision_id": revision_id,
        "revision_url": reverse("wiki-revision", kwargs={"lookup": revision_id}),
        "page_url": page_url,
        "page_title": row.title or f"Page {row.page_id or ''}".strip(),
        "diff_url": f"{page_url}?diff=prev&oldid={revision_id}" if page_url else None,
        "history_url": (
            wiki_history_url(_full_title(row.namespace, row.title)) if row.title else None
        ),
        "author_name": row.actor_name,
        "author_is_ip": row.actor_is_ip,
        "comment": row.comment,
        "is_new": row.is_new,
        "minor": row.minor,
        "bot": row.bot,
        "patrolled": row.patrolled,
        "byte_change": row.byte_change,
        "tags": row.tags,
        "watched": row.watched,
        "is_log": False,
        "can_rollback": can_rollback and row.is_current and bool(row.actor_username),
        "rollback_title": _full_title(row.namespace, row.title) if row.title else None,
        "rollback_user": row.actor_username,
        "can_thank": bool(
            viewer_authenticated
            and revision_id
            and row.actor_username
            and row.actor_username.casefold() != viewer_name.casefold()
        ),
        "thanked": revision_id in thanked_ids,
        "thank_url": (
            reverse("wiki-thank-revision", kwargs={"revision_id": revision_id})
            if revision_id
            else None
        ),
    }


def _log_row_dict(row: RecentChangeRow) -> dict:
    """Return one operation-log row as the recent-changes template expects it."""
    target_url = _log_target_url(row)
    return {
        "kind": row.kind,
        "timestamp": row.timestamp,
        "namespace": row.namespace,
        "revision_id": None,
        "revision_url": None,
        "page_url": target_url,
        "page_title": row.title or row.target_title or f"Page {row.page_id or ''}".strip(),
        "diff_url": None,
        "history_url": None,
        "author_name": row.actor_name,
        "author_is_ip": row.actor_is_ip,
        "comment": row.comment,
        "is_new": False,
        "minor": False,
        "bot": False,
        "patrolled": True,
        "byte_change": None,
        "tags": row.tags,
        "watched": False,
        "is_log": True,
        "can_rollback": False,
        "rollback_title": None,
        "rollback_user": "",
        "log_type": row.log_type,
        "log_type_url": (
            reverse("wiki-special-log", kwargs={"log_type": row.log_type})
            if row.log_type in LOG_TYPES
            else None
        ),
        "log_type_label": (
            gettext(LOG_TYPES[row.log_type].title) if row.log_type in LOG_TYPES else ""
        ),
        "log_action": gettext(row.log_action),
        "details_text": details_text(row),
        "target_url": target_url,
        "target_title": row.title,
    }


def _recent_rows(
    rows,
    *,
    can_rollback: bool,
    viewer=None,
    thanked_ids: frozenset[int] = frozenset(),
) -> list[dict]:
    """Render shared recent-change rows into template dictionaries."""
    return [
        (
            _revision_row_dict(
                row,
                can_rollback=can_rollback,
                viewer=viewer,
                thanked_ids=thanked_ids,
            )
            if row.kind == "revision"
            else _log_row_dict(row)
        )
        for row in rows
    ]


def _page_number(request) -> int:
    """Return the requested page number, defaulting to the first page."""
    try:
        return max(1, int(request.GET.get("page") or "1"))
    except ValueError:
        return 1


def _recent_changes_filter_state(request) -> tuple[RecentChangesFilters, dict]:
    """Parse the shared recent-changes filters and filter-bar values.

    Both the rendered page and the JSON updates endpoint use this so a live poll
    applies exactly the visibility and filter rules of the page it augments. The
    ``days`` window is clamped to ``DJANKI_RC_MAX_AGE_DAYS``; ``from``/``to`` are
    inclusive ISO-8601 timestamps or dates combined with that window, and
    ``subpageof`` narrows both sources to slash-delimited subpages of one title.

    Raises:
        InvalidRecentChangesFilter: If a timestamp or the subpage title is invalid.
    """
    defaults = recent_changes_defaults(request.user)
    max_age_days = recent_changes_max_age_days()
    days = _int_param(request, "days", defaults["days"], 1, max_age_days)
    limit = _int_param(request, "limit", defaults["limit"], 1, 500)
    namespace_ids = _namespace_ids(request)
    hide_minor = _flag_param(request, "hideminor", defaults["hide_minor"])
    hide_bots = _flag_param(request, "hidebots", defaults["hide_bots"])
    hide_anons = _flag_param(request, "hideanons", defaults["hide_anons"])
    hide_logged_in = _flag_param(request, "hideliu", False)
    hide_myself = _flag_param(request, "hidemyself", defaults["hide_myself"])
    hide_patrolled = _flag_param(request, "hidepatrolled", defaults["hide_patrolled"])
    hide_log = _flag_param(request, "hidelog", False)
    hide_categorization = _flag_param(request, "hidecategorization", False)
    user_filter = (request.GET.get("user") or "").strip()
    tag_filter = (request.GET.get("tag") or "").strip()
    raw_log_type = (request.GET.get("logtype") or "").strip()
    log_type = raw_log_type if raw_log_type in LOG_TYPE_EVENTS else ""
    from_raw = (request.GET.get("from") or "").strip()
    to_raw = (request.GET.get("to") or "").strip()
    subpage_raw = (request.GET.get("subpageof") or "").strip()

    from_timestamp = parse_recent_changes_timestamp(from_raw)
    to_timestamp = parse_recent_changes_timestamp(to_raw, end_of_day=True)
    subpage_of = None
    if subpage_raw:
        try:
            subpage_of = normalize_title(subpage_raw)
        except InvalidTitle as exc:
            raise InvalidRecentChangesFilter(f"Invalid subpage title: {subpage_raw}") from exc

    since = timezone.now() - timedelta(days=days)
    if from_timestamp is not None and from_timestamp > since:
        since = from_timestamp
    since_last = (
        request.GET.get("since") == "last"
        and request.user.is_authenticated
        and defaults["last_visit"] is not None
    )
    if since_last:
        last_visit = defaults["last_visit"]
        since = max(last_visit, from_timestamp) if from_timestamp is not None else last_visit

    filters = RecentChangesFilters(
        since=since,
        until=to_timestamp,
        namespaces=tuple(namespace_ids),
        user=user_filter,
        required_tags=(tag_filter,) if tag_filter else (),
        hide_minor=hide_minor,
        hide_bots=hide_bots,
        hide_anons=hide_anons,
        hide_logged_in=hide_logged_in,
        hide_myself=hide_myself,
        hide_patrolled=hide_patrolled,
        hide_log=hide_log,
        hide_categorization=hide_categorization,
        subpage_of=subpage_of,
        log_type=log_type,
    )
    return filters, {
        "days": days,
        "limit": limit,
        "namespace_ids": namespace_ids,
        "hide_minor": hide_minor,
        "hide_bots": hide_bots,
        "hide_anons": hide_anons,
        "hide_logged_in": hide_logged_in,
        "hide_myself": hide_myself,
        "hide_patrolled": hide_patrolled,
        "hide_log": hide_log,
        "hide_categorization": hide_categorization,
        "user_filter": user_filter,
        "tag_filter": tag_filter,
        "log_type": log_type,
        "from": from_raw,
        "to": to_raw,
        "subpageof": subpage_raw,
        "since_last": since_last,
        "defaults": defaults,
        "max_age_days": max_age_days,
    }


def _highlight_class(row: dict, rule) -> str:
    """Return the saved CSS class when ``row`` matches a bookmark's highlight rule.

    A rule combines one field (``title``, ``namespace`` or ``tag``) with a
    case-insensitive pattern. Title and namespace patterns match anywhere in the
    value, while a tag pattern must equal a tag name exactly. A blank rule or a
    missing pattern never highlights, so the rendering path stays inert without a
    saved bookmark.
    """
    if rule is None or not rule.highlight_pattern or not rule.highlight_css_class:
        return ""
    pattern = rule.highlight_pattern.casefold()
    matched = False
    if rule.highlight_field == "title":
        matched = pattern in str(row.get("page_title") or "").casefold()
    elif rule.highlight_field == "namespace":
        namespace = row.get("namespace")
        matched = (
            pattern == str(namespace) or pattern in namespace_name(int(namespace or 0)).casefold()
        )
    elif rule.highlight_field == "tag":
        matched = any(pattern == str(tag).casefold() for tag in row.get("tags") or ())
    return rule.highlight_css_class if matched else ""


def _apply_highlight(rows: list[dict], rule) -> None:
    """Attach ``highlight_class`` to every rendered row for the active rule."""
    for row in rows:
        row["highlight_class"] = _highlight_class(row, rule)


def _recent_changes_bookmark_post(request) -> HttpResponse:
    """Save or delete one named recent-changes filter for the signed-in reader."""
    if not request.user.is_authenticated:
        return HttpResponseForbidden("Sign in to save recent-changes filters.")
    action = (request.POST.get("action") or "").strip()
    if action == "save_bookmark":
        try:
            bookmark = save_recent_changes_bookmark(
                request.user,
                name=request.POST.get("name") or "",
                query=request.POST.get("query") or "",
                highlight_field=request.POST.get("highlight_field") or "",
                highlight_pattern=request.POST.get("highlight_pattern") or "",
                highlight_css_class=request.POST.get("highlight_css_class") or "",
            )
        except InvalidPreferences as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(reverse("wiki-recent-changes"))
        messages.success(request, f"Saved filter “{bookmark.name}”.")
        target = f"{reverse('wiki-recent-changes')}?{bookmark.query}"
        if bookmark.query:
            target = f"{target}&"
        return HttpResponseRedirect(f"{target}highlight={bookmark.pk}")
    if action == "delete_bookmark":
        raw_id = (request.POST.get("bookmark_id") or "").strip()
        if not raw_id.isdigit():
            return HttpResponseBadRequest("A valid saved filter is required.")
        delete_recent_changes_bookmark(request.user, int(raw_id))
        return HttpResponseRedirect(reverse("wiki-recent-changes"))
    return HttpResponseBadRequest("Unknown recent-changes action.")


def _group_row_dict(
    group: RecentChangeGroup,
    *,
    can_rollback: bool,
    viewer=None,
    thanked_ids: frozenset[int] = frozenset(),
) -> dict:
    """Render one page group with its preview and disclosure rows."""
    latest_rows = _recent_rows(
        group.rows[:1],
        can_rollback=can_rollback,
        viewer=viewer,
        thanked_ids=thanked_ids,
    )
    return {
        "title": group.title,
        "page_url": latest_rows[0]["page_url"] if latest_rows else None,
        "timestamp": group.timestamp,
        "count": group.count,
        "rows": _recent_rows(
            group.rows,
            can_rollback=can_rollback,
            viewer=viewer,
            thanked_ids=thanked_ids,
        ),
        "remaining_rows": _recent_rows(
            group.remaining,
            can_rollback=can_rollback,
            viewer=viewer,
            thanked_ids=thanked_ids,
        ),
        "has_more": bool(group.remaining),
    }


def _json_recent_rows(
    rows,
    *,
    can_rollback: bool,
    viewer=None,
    thanked_ids: frozenset[int] = frozenset(),
) -> list[dict]:
    """Render recent-change rows as JSON-safe dictionaries for live updates."""
    payloads = _recent_rows(
        rows,
        can_rollback=can_rollback,
        viewer=viewer,
        thanked_ids=thanked_ids,
    )
    for payload in payloads:
        payload["timestamp"] = payload["timestamp"].isoformat()
        payload["tags"] = list(payload["tags"])
    return payloads


def recent_changes_view(request) -> HttpResponse:
    """Render recent changes with MediaWiki-style filters and mixed rows.

    ``group=page`` paginates over page groups instead of rows and renders each
    group's newest rows behind a no-JavaScript ``details`` disclosure.
    ``live=1`` only marks the client toggle so ``djanki.js`` can start polling;
    it never changes the server-rendered stream. A POST saves or deletes one of
    the signed-in reader's named filter bookmarks.
    """
    if request.method == "POST":
        return _recent_changes_bookmark_post(request)
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET", "POST"])
    try:
        filters, state = _recent_changes_filter_state(request)
    except InvalidRecentChangesFilter as exc:
        return HttpResponseBadRequest(str(exc))
    group_by_page = request.GET.get("group") == "page"
    live_enabled = _flag_param(request, "live", False)
    can_rollback = can(request.user, "rollback")

    page_obj: RecentChangesPage | RecentChangesGroupPage
    groups: list[dict] = []
    rows: list[dict] = []
    if group_by_page:
        group_page = group_recent_changes(
            request.user,
            filters,
            state["limit"],
            _page_number(request),
        )
        page_obj = group_page
        revision_ids = [
            row.revision_id
            for group in group_page.groups
            for row in (*group.rows, *group.remaining)
            if row.revision_id is not None
        ]
        thanked_ids = frozenset(thanked_revision_ids(request.user, revision_ids))
        groups = [
            _group_row_dict(
                group,
                can_rollback=can_rollback,
                viewer=request.user,
                thanked_ids=thanked_ids,
            )
            for group in group_page.groups
        ]
        live_since = max(
            (group.timestamp for group in group_page.groups),
            default=timezone.now(),
        )
        total_rows = group_page.total_rows
        truncated = group_page.truncated
    else:
        row_page = merge_recent_changes(
            request.user,
            filters,
            state["limit"],
            _page_number(request),
        )
        page_obj = row_page
        groups = []
        revision_ids = [row.revision_id for row in row_page.rows if row.revision_id is not None]
        thanked_ids = frozenset(thanked_revision_ids(request.user, revision_ids))
        rows = _recent_rows(
            row_page.rows,
            can_rollback=can_rollback,
            viewer=request.user,
            thanked_ids=thanked_ids,
        )
        live_since = max((row.timestamp for row in row_page.rows), default=timezone.now())
        total_rows = row_page.paginator.count
        truncated = False

    if request.user.is_authenticated:
        touch_recent_changes_visit(request.user)

    highlight_rule = None
    highlight_raw = (request.GET.get("highlight") or "").strip()
    if request.user.is_authenticated and highlight_raw.isdigit():
        highlight_rule = get_recent_changes_bookmark(request.user, int(highlight_raw))
    _apply_highlight(rows, highlight_rule)
    for group in groups:
        _apply_highlight(group["rows"], highlight_rule)
        _apply_highlight(group["remaining_rows"], highlight_rule)

    bookmarks = list_recent_changes_bookmarks(request.user) if request.user.is_authenticated else []
    current_params = request.GET.copy()
    current_params.pop("page", None)
    current_params.pop("highlight", None)
    current_query = current_params.urlencode()

    page_params = request.GET.copy()
    page_params.pop("page", None)

    active_filter_count = sum(
        [
            bool(state["hide_minor"]),
            bool(state["hide_bots"]),
            bool(state["hide_anons"]),
            bool(state["hide_logged_in"]),
            bool(state["hide_myself"]),
            bool(state["hide_patrolled"]),
            bool(state["hide_log"]),
            bool(state["hide_categorization"]),
            bool(state["log_type"]),
            bool(state["user_filter"]),
            bool(state["tag_filter"]),
            bool(state["namespace_ids"]),
            bool(state["from"]),
            bool(state["to"]),
            bool(state["subpageof"]),
        ]
    )
    namespace_choices = [
        {"id": namespace["id"], "name": gettext(namespace["name"])}
        for namespace in namespaces_info()
    ]
    log_type_choices = [
        {"value": value, "label": gettext(LOG_TYPES[value].title)} for value in LOG_TYPE_ORDER
    ]
    namespace_ids = state["namespace_ids"]

    return render(
        request,
        "webui/recent_changes.html",
        {
            "page_query": f"&{page_params.urlencode()}" if page_params else "",
            "rows": rows,
            "groups": groups,
            "has_results": bool(rows or groups),
            "total_rows": total_rows,
            "truncated": truncated,
            "group_by_page": group_by_page,
            "live_enabled": live_enabled,
            "live_since": live_since.isoformat(),
            "page_obj": page_obj,
            "filters": {
                "days": state["days"],
                "limit": state["limit"],
                "namespace": ",".join(str(value) for value in namespace_ids),
                "user": state["user_filter"],
                "tag": state["tag_filter"],
                "logtype": state["log_type"],
                "hide_minor": state["hide_minor"],
                "hide_bots": state["hide_bots"],
                "hide_anons": state["hide_anons"],
                "hide_logged_in": state["hide_logged_in"],
                "hide_myself": state["hide_myself"],
                "hide_patrolled": state["hide_patrolled"],
                "hide_log": state["hide_log"],
                "hide_categorization": state["hide_categorization"],
                "from": state["from"],
                "to": state["to"],
                "subpageof": state["subpageof"],
            },
            "days_options": sorted(
                day
                for day in {1, 3, 7, 14, 30, 90, 365, state["days"]}
                if day <= state["max_age_days"]
            ),
            "max_age_days": state["max_age_days"],
            "limit_options": sorted({20, 50, 100, 250, 500, state["limit"]}),
            "selected_namespace": namespace_ids[0] if len(namespace_ids) == 1 else None,
            "selected_namespaces": set(namespace_ids),
            "tag_choices": _active_tag_names(),
            "hide_tags": request.GET.get("hidetags") in ("1", "true", "on"),
            "active_filter_count": active_filter_count,
            "namespaces": namespace_choices,
            "log_types": log_type_choices,
            "can_patrol": can(request.user, "patrol"),
            "since_last": state["since_last"],
            "last_visit": state["defaults"]["last_visit"],
            "bookmarks": bookmarks,
            "current_query": current_query,
            "highlight_rule": highlight_rule,
        },
    )


def recent_changes_updates_view(request) -> JsonResponse:
    """Return JSON rows newer than ``since`` for the live-update toggle.

    The endpoint reuses the page's filter parser and merged visibility pipeline,
    so it can only return rows the caller could see on ``/recent-changes/``. The
    result is bounded and keeps the newest first; ``latest`` is the newest row
    timestamp, or the supplied ``since`` when nothing changed.
    """
    if not can(request.user, "read"):
        return JsonResponse(
            {
                "error": {
                    "code": "permission_denied",
                    "message": gettext("You do not have permission to read recent changes."),
                }
            },
            status=403,
        )

    raw_since = (request.GET.get("since") or "").strip()
    parsed_since = parse_datetime(raw_since)
    if parsed_since is None:
        return JsonResponse(
            {
                "error": {
                    "code": "invalid_since",
                    "message": gettext("Use an ISO-8601 timestamp."),
                }
            },
            status=400,
        )
    if timezone.is_naive(parsed_since):
        parsed_since = timezone.make_aware(parsed_since, timezone.get_current_timezone())

    try:
        filters, _state = _recent_changes_filter_state(request)
    except InvalidRecentChangesFilter as exc:
        return JsonResponse(
            {
                "error": {
                    "code": "invalid_filter",
                    "message": str(exc),
                }
            },
            status=400,
        )
    effective_since = parsed_since
    if filters.since is not None and filters.since > effective_since:
        effective_since = filters.since
    filters = replace(filters, since=effective_since)
    limit = _int_param(request, "limit", 50, 1, 100)
    page_obj = merge_recent_changes(request.user, filters, limit, 1)
    fresh = [row for row in page_obj.rows if row.timestamp > parsed_since]
    latest = max((row.timestamp for row in fresh), default=parsed_since)
    revision_ids = [row.revision_id for row in fresh if row.revision_id is not None]
    return JsonResponse(
        {
            "rows": _json_recent_rows(
                fresh,
                can_rollback=can(request.user, "rollback"),
                viewer=request.user,
                thanked_ids=frozenset(thanked_revision_ids(request.user, revision_ids)),
            ),
            "latest": latest.isoformat(),
        }
    )


def opensearch_descriptor_view(request) -> HttpResponse:
    """Return the OpenSearch description document for browser search boxes."""
    from django.http import HttpResponse as _Response
    from django.utils.html import escape as _escape

    search_url = request.build_absolute_uri(reverse("wiki-search"))
    suggest_url = request.build_absolute_uri(reverse("api-search-opensearch"))
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">\n'
        "<ShortName>Djanki</ShortName>\n"
        "<Description>Search this Djanki wiki</Description>\n"
        f'<Url type="text/html" template="{_escape(search_url)}?q={{searchTerms}}"/>\n'
        f'<Url type="application/x-suggestions+json" '
        f'template="{_escape(suggest_url)}?q={{searchTerms}}"/>\n'
        "</OpenSearchDescription>\n"
    )
    return _Response(body, content_type="application/opensearchdescription+xml")


def search_view(request) -> HttpResponse:
    """Render the search form and, when ``q`` is present, the result list.

    The optional ``namespace`` parameter filters hits and is preserved across
    pagination. A query with fewer than three matches also offers close active
    titles as did-you-mean links.
    """
    query = (request.GET.get("q") or "").strip()
    namespace_ids = [
        namespace for namespace in _namespace_ids(request) if is_known_namespace(namespace)
    ]
    results = []
    suggestions = []
    page_obj = None
    if query:
        try:
            # The maintained Rust index answers when configured (top 100
            # hits); otherwise, and on failure, the database projection does.
            remote = remote_search_documents(
                query=query,
                user=request.user,
                namespaces=namespace_ids or None,
            )
            documents = (
                remote
                if remote is not None
                else search_documents(
                    query=query,
                    user=request.user,
                    namespaces=namespace_ids or None,
                )
            )
            page_obj = Paginator(documents, 50).get_page(request.GET.get("page"))
            results = [
                {
                    "document": document,
                    "snippet": search_snippet(document, query),
                    "title_html": highlight(document.title, query),
                    "snippet_html": highlight(search_snippet(document, query), query),
                    "page_url": reverse(
                        "wiki-page",
                        kwargs={
                            "title": _full_title(document.page.namespace, document.title),
                        },
                    ),
                    "namespace_name": namespace_name(document.page.namespace),
                    "updated_at": document.updated_at,
                }
                for document in page_obj
            ]
            if page_obj.paginator.count < 3:
                suggestions = [
                    {
                        "title": suggestion.title,
                        "page_url": _suggestion_url(suggestion),
                    }
                    for suggestion in search_suggestions(
                        query=query,
                        user=request.user,
                        namespaces=namespace_ids or None,
                    )
                ]
        except CorePermissionDenied:
            return HttpResponseForbidden(ui("You do not have permission to search this wiki."))
    namespace_choices = [
        {"id": entry["id"], "name": gettext(entry["name"]) if entry["name"] else ""}
        for entry in namespaces_info()
    ]
    selected_namespace = namespace_ids[0] if len(namespace_ids) == 1 else None
    selected_namespaces = set(namespace_ids)
    page_params = {"q": query}
    if namespace_ids:
        page_params["namespace"] = ",".join(str(value) for value in namespace_ids)
    return render(
        request,
        "webui/search.html",
        {
            "query": query,
            "results": results,
            "page_obj": page_obj,
            "suggestions": suggestions,
            "namespaces": namespace_choices,
            "selected_namespace": selected_namespace,
            "selected_namespaces": selected_namespaces,
            "page_query_prefix": f"{urlencode(page_params)}&",
        },
    )


def _suggestion_url(suggestion: SearchSuggestion) -> str:
    """Return the canonical page URL for a suggestion, including its namespace."""
    return reverse(
        "wiki-page",
        kwargs={"title": _full_title(suggestion.namespace, suggestion.title)},
    )


def _full_title(namespace: int, title: str) -> str:
    """Return a title with its namespace prefix, matching the page route."""
    from apps.core.namespaces import namespace_name

    name = namespace_name(namespace)
    return f"{name}:{title}" if name else title


def _page_url(page) -> str:
    """Return the canonical page URL for a stored page."""
    title = page.primary_title or f"Page {page.pk}"
    return reverse(
        "wiki-page",
        kwargs={"title": _full_title(page.namespace, title)},
    )


def watchlist_view(request) -> HttpResponse:
    """Render recent changes to the caller's watched pages.

    ``since=last`` restricts the list to revisions newer than the stored
    watermark; ``POST action=seen`` advances that watermark, and
    ``POST action=clear`` removes every watch row.
    """
    if not request.user.is_authenticated:
        return HttpResponseForbidden(ui("Sign in to view your watchlist"))
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "clear":
            clear_watchlist(request.user)
            return HttpResponseRedirect(reverse("wiki-watchlist"))
        if action == "seen":
            touch_watchlist_visit(request.user)
            return HttpResponseRedirect(reverse("wiki-watchlist"))
        return HttpResponseNotAllowed(["GET", "POST"])
    preferences = watchlist_defaults(request.user)
    last_visit = preferences["last_visit"]
    since_last = request.GET.get("since") == "last" and last_visit is not None
    days = _int_param(request, "days", preferences["days"], 1, 3650)
    limit = _int_param(request, "limit", preferences["limit"], 1, 500)
    hide_minor = _flag_param(request, "hideminor", preferences["hide_minor"])
    hide_bots = _flag_param(request, "hidebots", preferences["hide_bots"])

    queryset = Revision.objects.filter(
        page_id__in=watchlist_pages(request.user).values("pk"),
        deleted=False,
        suppressed=False,
    ).select_related("page", "author")
    if since_last:
        queryset = queryset.filter(created_at__gt=last_visit)
    else:
        queryset = queryset.filter(created_at__gte=timezone.now() - timedelta(days=days))
    if hide_minor:
        queryset = queryset.filter(minor=False)
    if hide_bots:
        queryset = queryset.filter(bot=False)
    queryset = annotate_byte_change(queryset).prefetch_related(
        active_primary_bindings_prefetch("page__title_bindings"),
        revision_tags_prefetch(),
    )
    page_obj = Paginator(queryset.order_by("-created_at", "-pk"), limit).get_page(
        request.GET.get("page")
    )
    can_patrol = can(request.user, "patrol")
    revision_ids = [revision.pk for revision in page_obj]
    rows = _revision_rows(
        page_obj,
        can_rollback=can(request.user, "rollback"),
        can_patrol=can_patrol,
        viewer=request.user,
        thanked_ids=frozenset(thanked_revision_ids(request.user, revision_ids)),
    )
    for row in rows:
        row["watched"] = True
        row["unread"] = last_visit is not None and row["revision"].created_at > last_visit
    page_params = request.GET.copy()
    page_params.pop("page", None)
    return render(
        request,
        "webui/watchlist.html",
        {
            "rows": rows,
            "page_obj": page_obj,
            "has_watched_pages": watchlist_pages(request.user).exists(),
            "page_query": f"&{page_params.urlencode()}" if page_params else "",
            "since_last": since_last,
            "last_visit": last_visit,
            "can_patrol": can_patrol,
            "filters": {
                "days": days,
                "limit": limit,
                "hide_minor": hide_minor,
                "hide_bots": hide_bots,
            },
        },
    )


def patrol_revision_view(request, revision_id: int) -> HttpResponse:
    """Mark one revision patrolled or unpatrolled from the browser."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not request.user.is_authenticated or not can(request.user, "patrol"):
        return HttpResponseForbidden(ui("You may not patrol revisions."))
    raw = (request.POST.get("patrolled") or "true").strip().lower()
    try:
        patrol_revision(
            revision_id=revision_id,
            actor=request.user,
            patrolled=raw not in {"false", "0", "no"},
        )
    except RevisionNotFound as exc:
        raise Http404 from exc
    target = request.POST.get("next") or reverse("wiki-recent-changes")
    if not url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        target = reverse("wiki-recent-changes")
    return HttpResponseRedirect(target)


def _safe_action_redirect(request, default: str) -> str:
    """Return the submitted ``next`` target when it is same-origin, else ``default``."""
    target = request.POST.get("next") or default
    if not url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return default
    return target


def suppress_revision_view(request, revision_id: int) -> HttpResponse:
    """POST: set or clear revision suppression through the core service.

    The service receives the page's current revision as ``base_revid`` so a
    concurrent edit is reported instead of silently changing visibility under an
    outdated page state. Permission, block and conflict failures are flashed and
    leave the revision untouched.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        revision = Revision.objects.select_related("page").get(pk=revision_id)
    except Revision.DoesNotExist as exc:
        raise Http404 from exc
    page = revision.page
    if not can(request.user, "suppress", page):
        return HttpResponseForbidden(ui("You may not change revision visibility."))

    raw = (request.POST.get("suppressed") or "").strip().lower()
    if raw not in {"true", "false", "1", "0"}:
        return HttpResponseBadRequest(ui("suppressed must be true or false."))
    suppressed = raw in {"true", "1"}
    reason = (request.POST.get("reason") or "").strip()

    try:
        suppress_revision(
            revision_id=revision.pk,
            author=request.user,
            suppressed=suppressed,
            base_revid=page.current_revision_id,
            reason=reason,
        )
    except EditConflict:
        messages.error(
            request,
            ui(
                "This page changed while you were updating revision visibility. Reload and try again."
            ),
        )
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            ui("The revision was suppressed.") if suppressed else ui("The revision was restored."),
        )
    return HttpResponseRedirect(
        _safe_action_redirect(
            request,
            reverse("wiki-revision", kwargs={"lookup": revision.pk}),
        )
    )


def _rollback_redirect(request, page) -> HttpResponseRedirect:
    """Return the safe post-rollback destination: ``next`` or the page history."""
    target = request.POST.get("next")
    if target and url_has_allowed_host_and_scheme(
        target,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return HttpResponseRedirect(target)
    title = page.primary_title or f"Page {page.pk}"
    return HttpResponseRedirect(wiki_history_url(_full_title(page.namespace, title)))


def rollback_view(request, title: str) -> HttpResponse:
    """POST: revert one editor's newest consecutive edits on a page.

    The form carries the displayed ``base_revid`` and the target account's
    username. Permission, protection, block and history failures are reported as a
    flash message and leave the page untouched; the core service performs the
    actual checks and atomic write.
    """
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        resolution = resolve_title(title)
    except (InvalidTitle, PageNotFound, RedirectLoop) as exc:
        raise Http404 from exc
    page = resolution.page
    if not (can(request.user, "rollback", page) and can(request.user, "edit", page)):
        return HttpResponseForbidden(ui("You may not roll back edits on this page."))

    raw_base_revid = request.POST.get("base_revid", "").strip()
    try:
        base_revid = int(raw_base_revid)
    except (TypeError, ValueError):
        return HttpResponseBadRequest(ui("A valid base revision is required."))

    username = (request.POST.get("user") or "").strip()
    target = WikiUser.objects.filter(username__iexact=username).first() if username else None
    if target is None:
        messages.error(
            request,
            ui("The editor whose edits should be reverted could not be found."),
        )
        return _rollback_redirect(request, page)

    summary = (request.POST.get("summary") or "").strip()
    try:
        rollback_page(
            page_id=page.pk,
            actor=request.user,
            target_user=target,
            base_revid=base_revid,
            summary=summary,
        )
    except DomainError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(request, ui("Rolled back edits by %(user)s.", user=target.username))
    return _rollback_redirect(request, page)


def watchlist_pages_view(request) -> HttpResponse:
    """Render the plain list of watched pages and set or clear their expiry."""
    if not request.user.is_authenticated:
        return HttpResponseForbidden(ui("Sign in to view your watchlist"))
    if request.method == "POST":
        return _watchlist_expiry_post(request)
    entries = watchlist_entries(request.user)
    page_obj = Paginator(entries, 50).get_page(request.GET.get("page"))
    rows = [
        {
            "page_url": _page_url(watch.page),
            "title": watch.page.primary_title or f"Page {watch.page_id}",
            "page_id": watch.page_id,
            "expires_at": watch.expires_at,
        }
        for watch in page_obj
    ]
    return render(
        request,
        "webui/watchlist_pages.html",
        {"rows": rows, "page_obj": page_obj},
    )


def _watchlist_expiry_post(request) -> HttpResponse:
    """Apply one per-page expiry change from the watched-pages form."""
    raw_page_id = (request.POST.get("page_id") or "").strip()
    try:
        page_id = int(raw_page_id)
    except (TypeError, ValueError):
        return HttpResponseBadRequest(ui("A valid page is required."))
    from apps.core.models.page import Page

    page = Page.objects.filter(pk=page_id, is_deleted=False).first()
    if page is None or not can(request.user, "read", page):
        raise Http404
    clears = request.POST.get("action") == "clear"
    try:
        expires_at = None if clears else expiry_from_request(request)
        set_watchlist_expiry(user=request.user, page=page, expires_at=expires_at)
    except (InvalidWatchExpiry, WatchNotFound, ValueError) as exc:
        messages.error(request, str(exc))
    return HttpResponseRedirect(reverse("wiki-watchlist-pages"))


def watchlist_raw_view(request) -> HttpResponse:
    """Edit the watchlist as a raw list of ``Namespace:Title`` lines.

    GET renders the textarea; POST adds or removes every valid line atomically
    and re-renders the page with per-title failures.
    """
    if not request.user.is_authenticated:
        return HttpResponseForbidden(ui("Sign in to view your watchlist"))
    if request.method not in ("GET", "POST"):
        return HttpResponseNotAllowed(["GET", "POST"])
    result: RawWatchlistResult | None = None
    raw_text = request.POST.get("titles", "")
    remove = request.POST.get("mode") == "remove"
    source_title = (request.POST.get("source") or "").strip()
    linked_error = ""
    if request.method == "POST":
        if request.POST.get("action") == "watch_linked":
            if not source_title:
                linked_error = ui("Enter a page title.")
            else:
                try:
                    resolution = resolve_title(source_title)
                except (InvalidTitle, PageNotFound, RedirectLoop):
                    linked_error = ui("That page could not be found.")
                else:
                    if not can(request.user, "read", resolution.page):
                        raise Http404
                    result = watch_linked_pages(
                        user=request.user,
                        source_page=resolution.page,
                    )
        else:
            result = edit_raw_watchlist(
                user=request.user,
                titles=raw_text.splitlines(),
                remove=remove,
            )
    return render(
        request,
        "webui/watchlist_raw.html",
        {
            "raw_text": raw_text,
            "mode": "remove" if remove else "add",
            "result": result,
            "source_title": source_title,
            "linked_error": linked_error,
        },
    )


def category_view(request, normalized) -> HttpResponse:
    """Render a missing category page with its visible members."""
    bindings = category_members(
        normalized.key,
        namespace=CATEGORY,
        hide_suppressed_revisions=not can_review_suppressed(request.user),
    )
    subcategories = []
    rows = []
    file_rows = []
    for binding in bindings:
        row = {
            "page_url": _page_url(binding.page),
            "title": binding.page.primary_title or f"Page {binding.page_id}",
        }
        if binding.page.namespace == CATEGORY:
            subcategories.append(row)
        elif binding.page.namespace == FILE:
            file_rows.append(row)
        else:
            rows.append(row)
    page_obj = Paginator(rows, 50).get_page(request.GET.get("category_page"))
    rows = list(page_obj)
    return render(
        request,
        "webui/category.html",
        {
            "title": normalized.full_title,
            "rows": rows,
            "file_rows": file_rows,
            "category_page_obj": page_obj,
            "subcategory_rows": subcategories,
            "page_category_rows": [],
            "is_category_page": True,
            "edit_url": wiki_edit_url(normalized.full_title),
        },
    )
