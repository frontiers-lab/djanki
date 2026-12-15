"""Parse and resolve the site-editable ``Djanki:Sidebar`` navigation.

The page is ordinary wiki content: interface administrators edit it like any
other page, and its history, protection and watchlist entries apply unchanged.
The syntax is MediaWiki's sidebar shape, trimmed to what Djanki can resolve:

``* Section``
    Start a navigation group. The text after ``*`` is the group heading.

``** Label|Target``
    Add a link. ``Target`` is one of:

    - an internal page title, alias or redirect (resolved to its canonical URL);
    - an absolute ``http``/``https`` URL;
    - a site-relative URL beginning with a single ``/``;
    - a ``Special:`` page name (``Special:RecentChanges``).

``** Label|Target|Icon``
    As above with an optional sprite icon name.

Blank lines and lines beginning with ``#`` are ignored, as are ``<!-- ... -->``
comments. A malformed line is skipped; the parsed navigation remains usable when
at least one group contains at least one valid link. A sidebar that exceeds the
size bounds below is rejected as a whole, so a bad page falls back to the static
navigation in ``webui/_site_nav.html`` rather than producing a partial tree.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TypedDict, cast
from urllib.parse import unquote, urlsplit

from django.core.cache import cache
from django.db import DatabaseError
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse

from apps.core.exceptions import InvalidTitle, PageNotFound, RedirectLoop
from apps.core.namespaces import namespace_name
from apps.core.services.titles import resolve_title
from apps.core.titles import normalize_title
from apps.interface.constants import SIDEBAR_KEY
from apps.interface.services.messages import CACHE_TTL_SECONDS, cache_generation, site_asset

logger = logging.getLogger("djanki.interface.sidebar")

MAX_GROUPS = 12
"""Group headings allowed in one sidebar."""

MAX_LINKS_PER_GROUP = 20
"""Links allowed in one group."""

MAX_LINKS = 80
"""Links allowed in the whole sidebar."""

MAX_TEXT_CHARS = 20_000
"""Raw page text ceiling; a larger page is not navigation."""

MAX_LINES = 400
"""Line ceiling; comments and blank lines count."""

MAX_HEADING_CHARS = 80
MAX_LABEL_CHARS = 80
MAX_TARGET_CHARS = 500
MAX_ICON_CHARS = 32

_ICON_NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
"""Sprite icon names are lower-case words with hyphens."""

_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)

_SPECIAL_ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    # Bespoke special pages keyed by route name.
    "allmessages": ("wiki-special-all-messages", {}),
    "block": ("wiki-special-block", {}),
    "botpasswords": ("wiki-special-bot-passwords", {}),
    "categorytree": ("wiki-special-category-tree", {}),
    "citethispage": ("wiki-special-cite-this-page", {}),
    "export": ("wiki-special-export", {}),
    "grouprights": ("wiki-special-group-rights", {}),
    "import": ("wiki-special-import", {}),
    "interwiki": ("wiki-special-interwiki", {}),
    "maintenance": ("wiki-special-maintenance", {}),
    "namespaces": ("wiki-special-namespaces", {}),
    "nuke": ("wiki-special-nuke", {}),
    "pageinfo": ("wiki-special-page-info", {}),
    "preferences": ("wiki-preferences", {}),
    "random": ("wiki-special-random", {}),
    "randompage": ("wiki-special-random", {}),
    "recentchanges": ("wiki-recent-changes", {}),
    "replacetext": ("wiki-special-replace-text", {}),
    "search": ("wiki-search", {}),
    "specialpages": ("wiki-special-index", {}),
    "statistics": ("wiki-special-statistics", {}),
    "tags": ("wiki-special-tags", {}),
    "unblock": ("wiki-special-unblock", {}),
    "upload": ("wiki-upload", {}),
    "userrights": ("wiki-special-user-rights", {}),
    "version": ("wiki-special-version", {}),
    "watchlist": ("wiki-watchlist", {}),
    # Declarative listings share ``wiki-special-listing``.
    "activeusers": ("wiki-special-listing", {"listing": "active-users"}),
    "allpages": ("wiki-special-listing", {"listing": "all-pages"}),
    "ancientpages": ("wiki-special-listing", {"listing": "ancient-pages"}),
    "blocks": ("wiki-special-listing", {"listing": "blocks"}),
    "brokenredirects": ("wiki-special-listing", {"listing": "broken-redirects"}),
    "categories": ("wiki-special-listing", {"listing": "categories"}),
    "deadendpages": ("wiki-special-listing", {"listing": "deadend-pages"}),
    "deletedpages": ("wiki-special-listing", {"listing": "deleted-pages"}),
    "doubleredirects": ("wiki-special-listing", {"listing": "double-redirects"}),
    "duplicatefiles": ("wiki-special-listing", {"listing": "duplicate-files"}),
    "externallinksearch": ("wiki-special-listing", {"listing": "external-link-search"}),
    "fewestrevisions": ("wiki-special-listing", {"listing": "fewest-revisions"}),
    "files": ("wiki-special-listing", {"listing": "files"}),
    "groups": ("wiki-special-listing", {"listing": "groups"}),
    "listadmins": ("wiki-special-listing", {"listing": "list-admins"}),
    "listbots": ("wiki-special-listing", {"listing": "list-bots"}),
    "listfiles": ("wiki-special-listing", {"listing": "files"}),
    "listusers": ("wiki-special-listing", {"listing": "users"}),
    "log": ("wiki-special-listing", {"listing": "log"}),
    "lonelypages": ("wiki-special-listing", {"listing": "lonely-pages"}),
    "lonelytalkpages": ("wiki-special-listing", {"listing": "lonely-talk-pages"}),
    "longpages": ("wiki-special-listing", {"listing": "long-pages"}),
    "mediastatistics": ("wiki-special-listing", {"listing": "media-statistics"}),
    "mimesearch": ("wiki-special-listing", {"listing": "mime-search"}),
    "mostcategories": ("wiki-special-listing", {"listing": "most-categories"}),
    "mostlinkedfiles": ("wiki-special-listing", {"listing": "most-linked-files"}),
    "mostlinkedpages": ("wiki-special-listing", {"listing": "most-linked-pages"}),
    "mostrevisions": ("wiki-special-listing", {"listing": "most-revisions"}),
    "mosttransclusions": ("wiki-special-listing", {"listing": "most-transclusions"}),
    "newfiles": ("wiki-special-listing", {"listing": "new-files"}),
    "newpages": ("wiki-special-listing", {"listing": "new-pages"}),
    "orphanedpages": ("wiki-special-listing", {"listing": "lonely-pages"}),
    "pageswithprop": ("wiki-special-listing", {"listing": "pages-with-prop"}),
    "prefixindex": ("wiki-special-listing", {"listing": "prefix-index"}),
    "protectedpages": ("wiki-special-listing", {"listing": "protected-pages"}),
    "protectedtitles": ("wiki-special-listing", {"listing": "protected-titles"}),
    "protectionlog": ("wiki-special-listing", {"listing": "protection-log"}),
    "redirects": ("wiki-special-listing", {"listing": "redirects"}),
    "relatedchanges": ("wiki-special-listing", {"listing": "related-changes"}),
    "recentchangeslinked": ("wiki-special-listing", {"listing": "related-changes"}),
    "shortpages": ("wiki-special-listing", {"listing": "short-pages"}),
    "trackingcategories": ("wiki-special-listing", {"listing": "tracking-categories"}),
    "uncategorizedcategories": (
        "wiki-special-listing",
        {"listing": "uncategorized-categories"},
    ),
    "uncategorizedfiles": ("wiki-special-listing", {"listing": "uncategorized-files"}),
    "uncategorizedimages": ("wiki-special-listing", {"listing": "uncategorized-images"}),
    "uncategorizedpages": ("wiki-special-listing", {"listing": "uncategorized-pages"}),
    "uncategorizedtemplates": (
        "wiki-special-listing",
        {"listing": "uncategorized-templates"},
    ),
    "unpatrolledpages": ("wiki-special-listing", {"listing": "unpatrolled-pages"}),
    "unusedcategories": ("wiki-special-listing", {"listing": "unused-categories"}),
    "unusedfiles": ("wiki-special-listing", {"listing": "unused-files"}),
    "unusedtemplates": ("wiki-special-listing", {"listing": "unused-templates"}),
    "usercontributions": ("wiki-special-listing", {"listing": "user-contributions"}),
    "users": ("wiki-special-listing", {"listing": "users"}),
    "wantedcategories": ("wiki-special-listing", {"listing": "wanted-categories"}),
    "wantedfiles": ("wiki-special-listing", {"listing": "wanted-files"}),
    "wantedpages": ("wiki-special-listing", {"listing": "wanted-pages"}),
    "wantedtemplates": ("wiki-special-listing", {"listing": "wanted-templates"}),
    "whatlinkshere": ("wiki-special-listing", {"listing": "what-links-here"}),
    "withoutinterwiki": ("wiki-special-listing", {"listing": "without-interwiki"}),
}
"""``Special:`` names accepted in a sidebar target.

Keys are case-folded with spaces and underscores removed. Only pages that exist
in Djanki are listed; an unknown ``Special:`` target is skipped like any other
invalid target, so a typo never turns into a redirect to an article.
"""


class NavItem(TypedDict):
    """One rendered navigation link."""

    label: str
    url: str
    icon: str
    kind: str
    namespace: int
    key: str
    active: bool


class NavGroup(TypedDict):
    """One rendered navigation group."""

    heading: str
    items: list[NavItem]


@dataclass(frozen=True)
class ParsedItem:
    """One ``** label|target|icon`` line before resolution."""

    label: str
    target: str
    icon: str = ""


@dataclass(frozen=True)
class ParsedGroup:
    """One ``* heading`` group before resolution."""

    heading: str
    items: tuple[ParsedItem, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ParsedSidebar:
    """The result of parsing raw sidebar text.

    ``errors`` is diagnostic only: malformed lines are skipped so one typo does
    not remove every other entry. ``overflow`` means a hard bound was exceeded and
    the caller must use the static fallback.
    """

    groups: tuple[ParsedGroup, ...] = ()
    errors: tuple[str, ...] = ()
    overflow: bool = False

    @property
    def is_valid(self) -> bool:
        """Return whether the parsed sidebar can replace the static fallback."""
        return bool(self.groups) and not self.overflow


def _invalid(errors: list[str], reason: str) -> ParsedSidebar:
    """Return an overflow result with the accumulated error lines."""
    errors.append(reason)
    return ParsedSidebar(errors=tuple(errors), overflow=True)


def _has_control(value: str) -> bool:
    """Return whether ``value`` contains a control character."""
    return any(ord(char) < 32 for char in value)


def parse_sidebar(text: str) -> ParsedSidebar:
    """Parse raw ``Djanki:Sidebar`` text without touching the database.

    The parser is deliberately forgiving for individual lines and strict about
    total size. Callers should use :func:`build_sidebar_navigation` to resolve
    targets and fall back to the built-in navigation.
    """
    errors: list[str] = []
    if not isinstance(text, str) or not text.strip():
        return ParsedSidebar()
    if len(text) > MAX_TEXT_CHARS:
        return _invalid(errors, f"text exceeds {MAX_TEXT_CHARS} characters")

    cleaned = _HTML_COMMENT.sub("", text)
    lines = cleaned.splitlines()
    if len(lines) > MAX_LINES:
        return _invalid(errors, f"text exceeds {MAX_LINES} lines")

    groups: list[tuple[str, list[ParsedItem]]] = []
    current: list[ParsedItem] | None = None
    total_links = 0

    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        if not line.startswith("*"):
            errors.append(f"line {number}: ignored non-navigation text")
            continue

        stars = len(line) - len(line.lstrip("*"))
        body = line[stars:].strip()
        if stars == 1:
            if not body:
                errors.append(f"line {number}: empty group heading")
                continue
            if len(body) > MAX_HEADING_CHARS or _has_control(body):
                errors.append(f"line {number}: invalid group heading")
                continue
            if len(groups) >= MAX_GROUPS:
                return _invalid(errors, f"more than {MAX_GROUPS} groups")
            groups.append((body, []))
            current = groups[-1][1]
            continue

        if stars != 2:
            errors.append(f"line {number}: unsupported nesting depth")
            continue

        parts = [part.strip() for part in body.split("|")]
        if len(parts) not in (2, 3):
            errors.append(f"line {number}: expected label|target or label|target|icon")
            continue
        label, target = parts[0], parts[1]
        icon = parts[2] if len(parts) == 3 else ""
        if not label or not target:
            errors.append(f"line {number}: label and target are required")
            continue
        if len(label) > MAX_LABEL_CHARS or _has_control(label):
            errors.append(f"line {number}: invalid label")
            continue
        if len(target) > MAX_TARGET_CHARS or _has_control(target):
            errors.append(f"line {number}: invalid target")
            continue
        if icon and (len(icon) > MAX_ICON_CHARS or not _ICON_NAME.match(icon)):
            errors.append(f"line {number}: invalid icon name")
            icon = ""

        if current is None:
            if len(groups) >= MAX_GROUPS:
                return _invalid(errors, f"more than {MAX_GROUPS} groups")
            groups.append(("", []))
            current = groups[-1][1]

        if total_links >= MAX_LINKS:
            return _invalid(errors, f"more than {MAX_LINKS} links")
        if len(current) >= MAX_LINKS_PER_GROUP:
            return _invalid(errors, f"more than {MAX_LINKS_PER_GROUP} links in one group")
        current.append(ParsedItem(label=label, target=target, icon=icon))
        total_links += 1

    resolved_groups = tuple(
        ParsedGroup(heading=heading, items=tuple(group_items))
        for heading, group_items in groups
        if group_items
    )
    return ParsedSidebar(groups=resolved_groups, errors=tuple(errors))


def _full_title(namespace: int, display_title: str) -> str:
    """Return a namespaced display title for ``reverse('wiki-page')``."""
    prefix = namespace_name(namespace)
    return f"{prefix}:{display_title}" if prefix else display_title


def _is_allowed_url(target: str) -> bool:
    """Return whether a sidebar target is a safe absolute or site-relative URL.

    Only ``http``/``https`` URLs and single-slash relative paths are accepted.
    Protocol-relative (``//host``) and scheme-only values (``javascript:``,
    ``data:``, ``mailto:``) are rejected so an interface page cannot inject an
    executable link.
    """
    if "\\" in target or _has_control(target) or any(char.isspace() for char in target):
        return False
    if target.startswith("//"):
        return False
    try:
        split = urlsplit(target)
    except ValueError:
        return False
    if split.scheme:
        return split.scheme.casefold() in {"http", "https"} and bool(split.netloc)
    return target.startswith("/")


def _special_key(name: str) -> str:
    """Normalize a ``Special:`` page name for map lookup."""
    return name.casefold().replace("_", "").replace(" ", "")


def _special_url(name: str) -> str | None:
    """Return the URL for a known ``Special:`` page, or ``None``."""
    entry = _SPECIAL_ROUTES.get(_special_key(name))
    if entry is None:
        return None
    route_name, kwargs = entry
    try:
        return reverse(route_name, kwargs=kwargs)
    except NoReverseMatch:
        logger.warning("Sidebar Special: target %r has no route", name)
        return None


def _page_item(parsed: ParsedItem) -> NavItem | None:
    """Resolve an internal title to its canonical page URL."""
    try:
        resolution = resolve_title(parsed.target)
    except (InvalidTitle, PageNotFound, RedirectLoop):
        return None
    except DatabaseError:
        logger.debug("Could not resolve sidebar target %r", parsed.target, exc_info=True)
        return None

    binding = resolution.canonical_binding
    try:
        url = reverse(
            "wiki-page",
            kwargs={"title": _full_title(binding.namespace, binding.display_title)},
        )
    except NoReverseMatch:  # pragma: no cover - the wiki-page route is always present
        return None
    return NavItem(
        label=parsed.label,
        url=url,
        icon=parsed.icon,
        kind="page",
        namespace=binding.namespace,
        key=binding.normalized_title,
        active=False,
    )


def _resolve_item(parsed: ParsedItem) -> NavItem | None:
    """Resolve one parsed link to a renderable item, or ``None`` when invalid."""
    target = parsed.target
    if target.casefold().startswith("special:"):
        url = _special_url(target.split(":", 1)[1])
        if url is None:
            return None
        return NavItem(
            label=parsed.label,
            url=url,
            icon=parsed.icon,
            kind="special",
            namespace=-1,
            key="",
            active=False,
        )
    if _is_allowed_url(target):
        return NavItem(
            label=parsed.label,
            url=target,
            icon=parsed.icon,
            kind="url",
            namespace=-1,
            key="",
            active=False,
        )
    return _page_item(parsed)


def resolve_sidebar(parsed: ParsedSidebar) -> list[NavGroup]:
    """Resolve every parsed link, dropping groups that no longer have items."""
    groups: list[NavGroup] = []
    for parsed_group in parsed.groups:
        resolved = [
            item
            for parsed_item in parsed_group.items
            if (item := _resolve_item(parsed_item)) is not None
        ]
        if resolved:
            groups.append(NavGroup(heading=parsed_group.heading, items=resolved))
    return groups


def _sidebar_cache_key() -> str:
    """Return the cache key for the current interface generation.

    The ``v1`` segment lets a future cached-item shape change without reading
    dictionaries written by an older worker.
    """
    return f"djanki.interface.sidebar.v1.{cache_generation()}"


def build_sidebar_navigation() -> list[NavGroup] | None:
    """Build the site navigation from ``Djanki:Sidebar``.

    Returns ``None`` when the page is absent, empty, invalid or contains no
    resolvable link. The parsed and resolved tree is cached under the interface
    cache generation, so an interface page write invalidates it immediately and
    a process-wide 60-second TTL bounds resolution drift after a page move.
    """
    text = site_asset(SIDEBAR_KEY)
    if not text or not text.strip():
        return None

    cache_key = _sidebar_cache_key()
    cached = cache.get(cache_key)
    if isinstance(cached, list):
        return cast(list[NavGroup], cached)

    parsed = parse_sidebar(text)
    if not parsed.is_valid:
        if parsed.errors:
            logger.warning(
                "Invalid Djanki:Sidebar, using built-in navigation: %s", "; ".join(parsed.errors)
            )
        return None
    groups = resolve_sidebar(parsed)
    if not groups:
        return None
    cache.set(cache_key, groups, CACHE_TTL_SECONDS)
    return groups


def sidebar_status() -> dict[str, object]:
    """Return the honest state of ``Djanki:Sidebar`` for administrator surfaces.

    ``state`` is ``absent`` (no page), ``empty``, ``invalid`` (parse errors or
    overflow), ``no_links`` (parses but no target resolves) or ``active``
    (actually supplying the navigation). Only ``active`` may be reported as
    supplying navigation; every other state uses the built-in fallback, and
    ``errors`` carries the parse diagnostics so a broken page is fixable
    instead of silently ignored.
    """
    text = site_asset(SIDEBAR_KEY)
    if not text:
        return {"state": "absent", "errors": [], "groups": 0}
    if not text.strip():
        return {"state": "empty", "errors": [], "groups": 0}
    parsed = parse_sidebar(text)
    if not parsed.is_valid:
        return {"state": "invalid", "errors": list(parsed.errors), "groups": 0}
    groups = resolve_sidebar(parsed)
    if not groups:
        return {"state": "no_links", "errors": list(parsed.errors), "groups": 0}
    return {"state": "active", "errors": list(parsed.errors), "groups": len(groups)}


def _normalize_path(value: str) -> str:
    """Normalize a URL path for active-item comparison."""
    decoded = unquote(value).replace("_", " ")
    return decoded.rstrip("/") or "/"


def _path_only(value: str) -> str:
    """Return a same-site path for ``value``; external URLs never match."""
    try:
        split = urlsplit(value)
    except ValueError:
        return ""
    if split.scheme or split.netloc:
        return ""
    return _normalize_path(split.path)


def _active_page_key(request: HttpRequest) -> tuple[int, str] | None:
    """Return the namespace and key of the page being viewed, if any."""
    match = getattr(request, "resolver_match", None)
    if match is None or getattr(match, "url_name", "") != "wiki-page":
        return None
    kwargs = getattr(match, "kwargs", None) or {}
    raw_title = str(kwargs.get("title", ""))
    if not raw_title:
        return None
    try:
        normalized = normalize_title(raw_title)
    except InvalidTitle:
        return None
    return normalized.namespace, normalized.key


def with_active_items(groups: list[NavGroup], request: HttpRequest) -> list[NavGroup]:
    """Return a copy of ``groups`` with the current item marked ``active``.

    Page links compare the request's resolved title, so an alias URL still marks
    the canonical page. URL and ``Special:`` links compare normalized paths.
    Cached groups are never mutated.
    """
    page_key = _active_page_key(request)
    request_path = _normalize_path(getattr(request, "path", ""))
    result: list[NavGroup] = []
    for group in groups:
        items: list[NavItem] = []
        for item in group["items"]:
            if page_key is not None and item["kind"] == "page":
                active = (item["namespace"], item["key"]) == page_key
            elif item["kind"] in {"url", "special"}:
                active = bool(request_path) and _path_only(item["url"]) == request_path
            else:
                active = False
            items.append(cast(NavItem, {**item, "active": active}))
        result.append(NavGroup(heading=group["heading"], items=items))
    return result


def active_sidebar_navigation(request: HttpRequest) -> list[NavGroup] | None:
    """Return the site navigation ready for rendering in ``request``.

    ``None`` tells the template to use the built-in static navigation.
    """
    groups = build_sidebar_navigation()
    if groups is None:
        return None
    return with_active_items(groups, request)


__all__ = [
    "MAX_GROUPS",
    "MAX_LINKS",
    "MAX_LINKS_PER_GROUP",
    "NavGroup",
    "NavItem",
    "ParsedGroup",
    "ParsedItem",
    "ParsedSidebar",
    "active_sidebar_navigation",
    "build_sidebar_navigation",
    "parse_sidebar",
    "resolve_sidebar",
    "sidebar_status",
    "with_active_items",
]
