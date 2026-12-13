"""Parse browser-supplied watchlist expiry values."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime


def parse_watch_expiry(raw: str) -> datetime | None:
    """Parse a watchlist expiry field into an aware datetime or ``None``.

    Blank values, ``infinite``, ``never`` and ``none`` mean the watch never
    expires. Date-only values expire at the end of that day in the current
    timezone; date-time values may be naive and are made aware.

    Raises:
        ValueError: If the value is not an ISO-8601 date, date-time or a known
            infinite marker.
    """
    value = raw.strip()
    if value.casefold() in ("", "infinite", "never", "none"):
        return None
    parsed = parse_datetime(value)
    if parsed is None:
        date_value = parse_date(value)
        if date_value is not None:
            parsed = datetime.combine(date_value, time(23, 59, 59))
    if parsed is None:
        raise ValueError("Use an ISO-8601 date/time, or leave blank for no expiry")
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def expiry_from_request(request) -> datetime | None:
    """Return the expiry a browser form asked for.

    A positive ``days`` field takes precedence over an ``expiry`` date/time
    field. With neither field the watch never expires.

    Raises:
        ValueError: If ``days`` is not a positive integer or ``expiry`` is not a
            valid ISO-8601 value.
    """
    raw_days = (request.POST.get("days") or "").strip()
    if raw_days:
        try:
            days = int(raw_days)
        except (TypeError, ValueError) as exc:
            raise ValueError("Days must be a whole number") from exc
        if days <= 0:
            raise ValueError("Days must be positive")
        return timezone.now() + timedelta(days=days)
    return parse_watch_expiry(request.POST.get("expiry") or "")
