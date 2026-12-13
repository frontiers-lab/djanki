"""Named-hook callbacks for watch-on-edit and watch-on-create preferences."""

from __future__ import annotations

from apps.core.models.page import Page
from apps.user.models import UserPreferences, Watch


def watch_after_change(
    *,
    event: str,
    target_type: str = "",
    target_id: int | None = None,
    actor=None,
    **_,
):
    """Add the changed page to the actor's watchlist when their preference says so.

    Anonymous edits and non-page events are ignored. A missing preference row means
    the model defaults apply (watch on both create and edit), matching MediaWiki's
    default behaviour.
    """
    if target_type != "page" or target_id is None:
        return
    if actor is None or not getattr(actor, "is_authenticated", False):
        return

    preferences = UserPreferences.objects.filter(user=actor).first()
    if event == "page.created":
        enabled = preferences.watch_on_create if preferences else True
    elif event == "page.edited":
        enabled = preferences.watch_on_edit if preferences else True
    else:
        return
    if not enabled:
        return

    page = Page.objects.filter(pk=target_id).first()
    if page is not None:
        watch, created = Watch.objects.get_or_create(user=actor, page=page)
        if not created and not watch.is_active:
            watch.expires_at = None
            watch.save(update_fields=["expires_at"])
