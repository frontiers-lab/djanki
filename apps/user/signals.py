"""Authentication signals that keep grants and session preferences current."""

from __future__ import annotations

from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver

from apps.user.services.autoconfirm import maybe_autoconfirm
from apps.user.services.preferences import get_preferences
from apps.user.services.rights import sync_user_groups


@receiver(user_logged_in, dispatch_uid="user.sync_rights_on_login")
def apply_login_state(sender, request, user, **kwargs) -> None:
    """Drop expired grants and load language/timezone preferences into the session."""
    sync_user_groups(user)
    maybe_autoconfirm(user)
    preferences = get_preferences(user)
    if preferences.language:
        request.session["_language"] = preferences.language
    if preferences.timezone:
        request.session["djanki_timezone"] = preferences.timezone
    if preferences.text_direction:
        request.session["_text_direction"] = preferences.text_direction
    else:
        request.session.pop("_text_direction", None)
