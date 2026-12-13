"""Template context shared by every server-rendered page."""

from __future__ import annotations

from django.http import HttpRequest

from apps.echo.services.notifications import unread_notification_count


def notification_count(request: HttpRequest) -> dict[str, int]:
    """Return the signed-in reader's unread notification count."""
    return {"unread_notification_count": unread_notification_count(getattr(request, "user", None))}
