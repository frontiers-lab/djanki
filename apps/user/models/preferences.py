"""Typed per-user preferences for the interface, email, watchlist and RC."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class UserPreferences(models.Model):
    """One user's editable preferences.

    MediaWiki keeps these in a key/value ``user_properties`` table. Djanki uses
    typed columns instead: every option is validated in
    :mod:`apps.user.services.preferences`, and the read path never needs a JSON
    lookup. ``gadgets`` is the exception: it is an open-ended list of gadget page
    titles, so it is stored as JSON with ``None`` meaning "use the gadgets'
    defaults". A row is created lazily, so accounts that never open preferences
    keep the model defaults.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="preferences",
    )

    # Internationalisation. Empty means "follow the site default".
    language = models.CharField(max_length=16, blank=True, default="")
    timezone = models.CharField(max_length=64, blank=True, default="")
    # Empty follows the interface language; ``ltr``/``rtl`` override it.
    text_direction = models.CharField(
        max_length=8,
        blank=True,
        default="",
        help_text="Empty follows the interface language; ltr or rtl overrides it.",
    )

    # User profile. ``real_name`` and ``email`` stay on ``WikiUser``.
    signature = models.CharField(max_length=255, blank=True, default="")

    # Email options.
    email_allow = models.BooleanField(default=True)
    email_allow_new_users = models.BooleanField(default=True)

    # Watchlist options.
    watch_on_edit = models.BooleanField(default=True)
    watch_on_create = models.BooleanField(default=True)
    watchlist_days = models.PositiveSmallIntegerField(default=7)
    watchlist_limit = models.PositiveSmallIntegerField(default=50)
    watchlist_hide_minor = models.BooleanField(default=False)
    watchlist_hide_bots = models.BooleanField(default=False)
    watchlist_email = models.BooleanField(default=False)
    watchlist_last_visit = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the reader last marked the watchlist seen.",
    )
    watchlist_feed_token_hash = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        help_text="SHA-256 hex digest of the private watchlist feed token.",
    )

    # Recent-changes options.
    rc_days = models.PositiveSmallIntegerField(default=7)
    rc_limit = models.PositiveSmallIntegerField(default=50)
    rc_hide_minor = models.BooleanField(default=False)
    rc_hide_bots = models.BooleanField(default=False)
    rc_hide_anons = models.BooleanField(default=False)
    rc_hide_patrolled = models.BooleanField(default=False)
    rc_hide_myself = models.BooleanField(default=False)
    rc_last_visit = models.DateTimeField(null=True, blank=True)

    # Gadget selection. ``None`` means "no explicit choice yet, use the
    # definitions' defaults"; a list stores the complete set of enabled gadget
    # page titles, so a reader can also turn a default gadget off.
    gadgets = models.JSONField(default=None, null=True, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "User preferences"
        verbose_name_plural = "User preferences"

    def __str__(self) -> str:
        """Return the owner's username."""
        return f"Preferences for {self.user.get_username()}"
