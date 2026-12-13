"""Saved recent-changes filters and optional row-highlight rule per user."""

from __future__ import annotations

from django.conf import settings
from django.db import models

HIGHLIGHT_FIELDS = (
    ("title", "Title"),
    ("namespace", "Namespace"),
    ("tag", "Tag"),
)
"""Fields a simple highlight rule can match."""


class RecentChangesBookmark(models.Model):
    """One named recent-changes filter saved by a signed-in reader.

    ``query`` is the URL-encoded filter portion of ``/recent-changes/`` (without
    ``page`` or ``highlight``), so applying a bookmark is an ordinary GET link and
    the page parser validates every value again. One optional highlight rule turns
    matching rows into a CSS class; the class name is validated on save and never
    accepts arbitrary markup.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="recent_changes_bookmarks",
    )
    name = models.CharField(max_length=100)
    query = models.CharField(max_length=2000, blank=True, default="")
    highlight_field = models.CharField(
        max_length=16,
        blank=True,
        default="",
        choices=HIGHLIGHT_FIELDS,
    )
    highlight_pattern = models.CharField(max_length=255, blank=True, default="")
    highlight_css_class = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Recent changes bookmark"
        verbose_name_plural = "Recent changes bookmarks"
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "name"],
                name="uniq_user_recent_changes_bookmark_name",
            ),
        ]

    def __str__(self) -> str:
        """Return the bookmark name."""
        return self.name
