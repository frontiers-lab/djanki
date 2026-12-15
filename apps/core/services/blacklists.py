"""Title, username and external-link blacklists (ADR 0041, issue #27).

Patterns come from two unioned layers: the DB-backed ``SiteConfig`` fields
edited through the native governance UI (effective on the next request, no
restart) and the operator's environment settings, which stay available as a
deployment-owned floor that the UI cannot remove.

Each setting holds one case-insensitive regular expression per line. Blank lines
and lines starting with ``#`` are ignored. Matching uses :meth:`re.Pattern.search`,
so a line blocks whenever it appears anywhere in the value; anchor with ``^`` and
``$`` for an exact match.

Patterns are compiled once per distinct settings value and cached, because every
page write consults them. They are trusted operator configuration: keep them
linear-time and avoid nested quantifiers or ambiguous alternations, which can
backtrack catastrophically on hostile input. An invalid line is logged and
skipped rather than breaking the request path.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from django.conf import settings

from apps.core.exceptions import SpamDetected, TitleBlacklisted
from apps.core.titles import NormalizedTitle, normalize_title

logger = logging.getLogger(__name__)

TITLE_BLACKLIST_SETTING = "DJANKI_TITLE_BLACKLIST"
"""Settings name holding the page-title blacklist."""

USERNAME_BLACKLIST_SETTING = "DJANKI_USERNAME_BLACKLIST"
"""Settings name holding the account-name blacklist."""

SPAM_BLACKLIST_SETTING = "DJANKI_SPAM_BLACKLIST"
"""Settings name holding the external-URL spam blacklist."""

_URL_PATTERN = re.compile(r"https?://[^\s<>\"'\]\)\}]+", re.IGNORECASE)
"""Bare and link-embedded http(s) URLs. Internal ``[[...]]`` targets have no scheme."""

_URL_TRAILING_PUNCTUATION = ".,;:!?'\""
"""Sentence punctuation stripped from the end of a matched bare URL."""


@lru_cache(maxsize=16)
def _compiled_patterns(raw: str) -> tuple[re.Pattern[str], ...]:
    """Compile a newline-separated pattern list once and cache it by its raw value."""
    patterns: list[re.Pattern[str]] = []
    for line in raw.splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        try:
            patterns.append(re.compile(candidate, re.IGNORECASE))
        except re.error:
            logger.warning("Ignoring invalid blacklist pattern: %s", candidate)
    return tuple(patterns)


DB_FIELD_BY_SETTING = {
    TITLE_BLACKLIST_SETTING: "title_blacklist",
    USERNAME_BLACKLIST_SETTING: "username_blacklist",
    SPAM_BLACKLIST_SETTING: "spam_blacklist",
}
"""SiteConfig field holding the DB layer for each blacklist setting."""


def _setting_patterns(setting_name: str) -> tuple[re.Pattern[str], ...]:
    """Return the compiled patterns configured under ``setting_name``."""
    raw = getattr(settings, setting_name, "") or ""
    return _compiled_patterns(raw)


def _db_patterns(setting_name: str) -> tuple[re.Pattern[str], ...]:
    """Return compiled DB-layer patterns for ``setting_name``.

    The row is read fresh on every check so a governance-UI edit applies to
    the very next write; only compilation is cached, keyed by the raw text.
    A missing table (early migration) degrades to the environment layer.
    """
    field = DB_FIELD_BY_SETTING.get(setting_name)
    if field is None:
        return ()
    from django.db import DatabaseError

    from apps.core.models.site import SiteConfig

    try:
        raw = SiteConfig.objects.filter(pk=1).values_list(field, flat=True).first() or ""
    except DatabaseError:
        return ()
    return _compiled_patterns(raw)


def invalid_blacklist_lines(raw: str) -> list[str]:
    """Return the non-comment lines of ``raw`` that do not compile as regexes."""
    invalid: list[str] = []
    for line in (raw or "").splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        try:
            re.compile(candidate, re.IGNORECASE)
        except re.error:
            invalid.append(candidate)
    return invalid


def matches_blacklist(value: str, setting_name: str) -> bool:
    """Return whether ``value`` matches the DB or environment blacklist layer.

    Matching is case-insensitive and uses ``search`` semantics. Empty layers
    never match, so the default configuration is a no-op.
    """
    patterns = _db_patterns(setting_name) + _setting_patterns(setting_name)
    return any(pattern.search(value) for pattern in patterns)


def check_title_allowed(normalized: NormalizedTitle) -> None:
    """Raise :class:`TitleBlacklisted` when a normalized full title is blocked.

    ``normalized.full_title`` includes the namespace prefix, so a pattern can
    target one namespace without matching the same text in another.
    """
    if matches_blacklist(normalized.full_title, TITLE_BLACKLIST_SETTING):
        raise TitleBlacklisted(
            f"The title '{normalized.full_title}' is blocked by the title blacklist",
            details={"title": normalized.full_title},
        )


def check_property_titles_allowed(properties: dict, namespace: int) -> None:
    """Check the primary title and every alias in a properties object.

    The caller must have validated the properties shape first. Non-string values
    are ignored here; shape validation reports them with its own error.
    """
    titles = properties.get("titles")
    if not isinstance(titles, dict):
        return
    primary = titles.get("primary")
    if isinstance(primary, str):
        check_title_allowed(normalize_title(primary, namespace))
    aliases = titles.get("aliases")
    if isinstance(aliases, list):
        for alias in aliases:
            if isinstance(alias, str):
                check_title_allowed(normalize_title(alias, namespace))


def is_username_blacklisted(username: str) -> bool:
    """Return whether a requested account name matches the username blacklist."""
    return matches_blacklist(username, USERNAME_BLACKLIST_SETTING)


def extract_external_urls(text: str) -> list[str]:
    """Return the http(s) URLs in ``text`` with trailing punctuation trimmed.

    The scanner sees bare URLs, Markdown link targets, Wikitext ``[url label]``
    targets and Markdown autolinks alike. Internal links carry no scheme and are
    therefore never returned.
    """
    if not isinstance(text, str):
        return []
    urls: list[str] = []
    for match in _URL_PATTERN.finditer(text):
        url = match.group(0).rstrip(_URL_TRAILING_PUNCTUATION)
        if url:
            urls.append(url)
    return urls


def check_content_allowed(text: str) -> None:
    """Raise :class:`SpamDetected` when new main-slot text carries a blocked URL.

    Only the supplied (new) text is scanned; historical revisions and unchanged
    slots are never inspected. The first matching URL is reported in the details.
    """
    for url in extract_external_urls(text):
        if matches_blacklist(url, SPAM_BLACKLIST_SETTING):
            raise SpamDetected(
                "External links matching the spam blacklist are not allowed",
                details={"url": url},
            )
