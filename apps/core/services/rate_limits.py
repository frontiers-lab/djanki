"""Per-action write rate limits backed by Django's cache.

The operator configures limits in ``settings.DJANKI_RATE_LIMITS`` (ADR 0061), in
the spirit of MediaWiki's ``$wgRateLimits``: every action maps actor classes to
``[count, window_seconds]``. The counter is a fixed window keyed by action,
actor class, identity and window number, so an expired window simply starts a
new cache key. Counters live in the configured cache backend and never touch the
database, so the service adds no model, migration or dependency.

A missing or empty configuration, an action without a rule for the actor's
class, or an anonymous request without a usable IP is a no-op.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from functools import lru_cache
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.core.exceptions import RateLimited
from apps.core.models.revision import Revision
from apps.user.services.autoconfirm import autoconfirm_thresholds

logger = logging.getLogger(__name__)

CACHE_KEY_PREFIX = "djanki:ratelimit"
"""Prefix shared by every counter so operators can recognize them in a cache dump."""

ACTOR_CLASSES = frozenset({"user", "newbie", "anon", "ip"})
"""Actor classes a rule may name."""

RateRule = tuple[int, int]
"""One rule: ``(count, window_seconds)``."""

RateLimits = dict[str, dict[str, RateRule]]
"""Parsed configuration: action -> actor class -> rule."""

_EXEMPT: ContextVar[bool] = ContextVar("djanki_rate_limit_exempt", default=False)
"""Whether nested service writes should skip their own limits."""

_COMPACT_RULE = re.compile(
    r"^(?P<action>[A-Za-z0-9_.-]+):(?P<actor>[A-Za-z]+)" r"=(?P<count>\d+)/(?P<window>\d+)$"
)


@contextmanager
def rate_limits_exempt() -> Iterator[None]:
    """Suspend rate-limit counting for nested service calls in this context.

    A move and an upload perform internal edit writes (a redirect page or a
    description page). Those writes belong to the outer action and must not
    consume an additional ``edit`` token, so the outer service wraps them.
    """
    token = _EXEMPT.set(True)
    try:
        yield
    finally:
        _EXEMPT.reset(token)


def _normalise_rule(value: Any) -> RateRule | None:
    """Return a validated ``(count, window)`` rule, or ``None`` when invalid."""
    if isinstance(value, str):
        parts = value.split("/", 1)
        if len(parts) != 2:
            return None
        value = parts
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        count = int(value[0])
        window = int(value[1])
    except (TypeError, ValueError):
        return None
    if count <= 0 or window <= 0:
        return None
    return count, window


def _parse_mapping(raw: dict[str, Any]) -> RateLimits:
    """Return a validated mapping, dropping entries with an unknown class or bad rule."""
    parsed: RateLimits = {}
    for action, actors in raw.items():
        if not isinstance(action, str) or not isinstance(actors, dict):
            logger.warning("Ignoring malformed rate-limit action %r", action)
            continue
        rules: dict[str, RateRule] = {}
        for actor, value in actors.items():
            if actor not in ACTOR_CLASSES:
                logger.warning("Ignoring rate-limit rule for unknown actor class %r", actor)
                continue
            rule = _normalise_rule(value)
            if rule is None:
                logger.warning("Ignoring malformed rate-limit rule %s:%s=%r", action, actor, value)
                continue
            rules[actor] = rule
        if rules:
            parsed[action] = rules
    return parsed


@lru_cache(maxsize=32)
def _parse_text(raw: str) -> RateLimits:
    """Parse a JSON or compact configuration string once per distinct value."""
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            logger.warning("Ignoring DJANKI_RATE_LIMITS: invalid JSON")
            return {}
        if not isinstance(data, dict):
            logger.warning("Ignoring DJANKI_RATE_LIMITS: the JSON value must be an object")
            return {}
        return _parse_mapping(data)

    parsed: RateLimits = {}
    for entry in text.split(";"):
        entry = entry.strip()
        if not entry:
            continue
        match = _COMPACT_RULE.match(entry)
        if match is None:
            logger.warning("Ignoring malformed DJANKI_RATE_LIMITS entry %r", entry)
            continue
        actor = match.group("actor")
        if actor not in ACTOR_CLASSES:
            logger.warning("Ignoring rate-limit rule for unknown actor class %r", actor)
            continue
        rule = _normalise_rule(f"{match.group('count')}/{match.group('window')}")
        if rule is None:
            logger.warning("Ignoring malformed DJANKI_RATE_LIMITS entry %r", entry)
            continue
        parsed.setdefault(match.group("action"), {})[actor] = rule
    return parsed


def load_rate_limits(raw: object | None = None) -> RateLimits:
    """Return the parsed configuration, reading ``settings.DJANKI_RATE_LIMITS`` by default.

    Tests may pass a mapping or string directly. Malformed entries are logged and
    skipped rather than raising, so a typo cannot take the write path down.
    """
    if raw is None:
        raw = getattr(settings, "DJANKI_RATE_LIMITS", "")
    if isinstance(raw, dict):
        return _parse_mapping(raw)
    return _parse_text(str(raw or ""))


def _is_newbie(user) -> bool:
    """Return whether a signed-in account is below the site's autoconfirm thresholds.

    This mirrors :mod:`apps.user.services.autoconfirm` without promoting anyone:
    a member of ``autoconfirmed`` is never a newbie, and an account is a newbie
    while it is younger than the configured age or has fewer edits than the
    configured count. A site with both thresholds at zero classifies everyone as
    an ordinary ``user``.
    """
    if getattr(user, "is_superuser", False):
        return False
    if user.groups.filter(name="autoconfirmed").exists():
        return False
    age_days, edit_count = autoconfirm_thresholds()
    if age_days <= 0 and edit_count <= 0:
        return False
    if age_days > 0:
        joined = getattr(user, "date_joined", None)
        if joined is None or timezone.now() - joined < timedelta(days=age_days):
            return True
    if edit_count > 0:
        if Revision.objects.filter(author=user, deleted=False).count() < edit_count:
            return True
    return False


def _actor_class(actor, rules: dict[str, RateRule]) -> str:
    """Return the actor class used to select a rule for ``actor``.

    ``None`` means a registration request, which is keyed by IP like MediaWiki's
    ``register`` limit. Anonymous page writes use ``anon``. Signed-in accounts
    are ``newbie`` only when a newbie rule exists and the thresholds say so.
    """
    if actor is None:
        return "ip"
    if not getattr(actor, "is_authenticated", False):
        return "anon"
    if "newbie" in rules and _is_newbie(actor):
        return "newbie"
    return "user"


def _identity(actor, actor_class: str, request_ip: str | None) -> str:
    """Return the stable counter key for the actor, or ``""`` when none is usable."""
    if actor_class in {"anon", "ip"}:
        return request_ip or ""
    pk = getattr(actor, "pk", None)
    return str(pk) if pk is not None else ""


def _counter_key(action: str, actor_class: str, identity: str, window_start: int) -> str:
    """Return the cache key for one actor in one fixed window."""
    return f"{CACHE_KEY_PREFIX}:{action}:{actor_class}:{identity}:{window_start}"


def _now() -> float:
    """Return the current epoch seconds; tests replace this to pin a window."""
    return time.time()


def _increment(key: str, window: int) -> int:
    """Increment a fixed-window counter and return its new value.

    ``cache.add`` seeds the counter once, so concurrent first requests cannot
    both start from zero. ``incr`` is atomic in the shared cache backends; the
    local-memory backend is only used for development and tests.
    """
    cache.add(key, 0, timeout=window)
    try:
        return int(cache.incr(key))
    except ValueError:
        cache.add(key, 1, timeout=window)
        return 1


def check_rate_limit(
    action: str,
    actor,
    request_ip: str | None = None,
    *,
    now: float | None = None,
) -> int | None:
    """Count one attempt for ``action`` and raise :class:`RateLimited` when over.

    Returns the running count when a rule applied, or ``None`` when the action is
    disabled, the actor class has no rule, or an anonymous request has no IP.
    Callers do not need to branch on the result; the counter is incremented as a
    side effect. ``now`` is injectable so tests can cross a window boundary.
    """
    if _EXEMPT.get():
        return None
    rules = load_rate_limits().get(action)
    if not rules:
        return None
    actor_class = _actor_class(actor, rules)
    rule = rules.get(actor_class)
    if rule is None and actor_class == "newbie":
        actor_class = "user"
        rule = rules.get("user")
    if rule is None:
        return None
    identity = _identity(actor, actor_class, request_ip)
    if not identity:
        return None

    limit, window = rule
    current = _now() if now is None else now
    window_start = int(current // window) * window
    count = _increment(_counter_key(action, actor_class, identity, window_start), window)
    if count <= limit:
        return count

    retry_after = max(1, math.ceil(window_start + window - current))
    raise RateLimited(
        details={
            "action": action,
            "actor": actor_class,
            "limit": limit,
            "window": window,
            "retry_after": retry_after,
        }
    )


__all__ = [
    "ACTOR_CLASSES",
    "CACHE_KEY_PREFIX",
    "RateLimits",
    "RateRule",
    "check_rate_limit",
    "load_rate_limits",
    "rate_limits_exempt",
]
