"""Projection of interface-message overrides stored as ``Djanki:`` pages."""

from __future__ import annotations

from django.db import models


class InterfaceMessage(models.Model):
    """One resolved override for an interface key and language.

    The model is a projection, not a source of truth: pages in the ``Djanki``
    namespace (ID 8, still accepted under the legacy ``MediaWiki`` alias) are
    authoritative and their revisions remain the history. A row is re-created on
    every revision that touches such a page and removed when the page is deleted.
    ``language`` is empty for the site-default page (``Djanki:<key>``) and a
    language tag for a language subpage (``Djanki:<key>/<lang>``).
    """

    key = models.CharField(
        max_length=255,
        help_text="Message key: the stable identifier used by templates and code.",
    )
    language = models.CharField(
        max_length=35,
        blank=True,
        default="",
        help_text="Language tag, or empty for the site-wide default.",
    )
    text = models.TextField(help_text="Raw main-slot text of the message page.")
    page = models.ForeignKey(
        "core.Page",
        on_delete=models.CASCADE,
        related_name="interface_messages",
    )
    source_revision = models.ForeignKey(
        "core.Revision",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="interface_messages",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Interface message"
        verbose_name_plural = "Interface messages"
        constraints = [
            models.UniqueConstraint(
                fields=["key", "language"],
                name="uniq_interface_message_key_language",
            ),
        ]
        ordering = ["key", "language"]

    def __str__(self) -> str:
        """Return ``key`` plus the language qualifier when present."""
        return f"{self.key}/{self.language}" if self.language else self.key
