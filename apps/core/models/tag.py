"""Revision-scoped change tag registry and applications (ADR 0026)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class ChangeTag(models.Model):
    """A named tag that can be applied to revisions.

    ``name`` is the stable, MediaWiki-compatible identifier used by the API and
    the adapter. ``display_name`` is optional presentation text; when empty the
    site falls back to ``name``. Deactivating a tag hides it from new
    applications without deleting its history.
    """

    name = models.CharField(max_length=64, unique=True, verbose_name="Name")
    display_name = models.CharField(max_length=255, blank=True, default="")
    description = models.TextField(blank=True, default="")
    active = models.BooleanField(default=True, db_index=True)
    defined_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="defined_change_tags",
        verbose_name="Defined by",
    )
    defined_by_name = models.CharField(max_length=150, blank=True, default="")
    defined_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Change tag"
        verbose_name_plural = "Change tags"
        ordering = ["name"]
        permissions = [
            ("manage_change_tags", "Can define, activate and deactivate change tags"),
            ("apply_change_tags", "Can apply change tags to revisions"),
        ]

    def __str__(self) -> str:
        """Return the tag's stable name."""
        return self.name

    @property
    def label(self) -> str:
        """Return the display name, falling back to the stable name."""
        return self.display_name or self.name


class RevisionTag(models.Model):
    """One change tag applied to one revision.

    The pair is unique and the row records the applying actor so tag usage can be
    audited independently of the revision's author.
    """

    revision = models.ForeignKey(
        "Revision",
        on_delete=models.CASCADE,
        related_name="revision_tags",
        verbose_name="Revision",
    )
    tag = models.ForeignKey(
        ChangeTag,
        on_delete=models.PROTECT,
        related_name="revisions",
        verbose_name="Tag",
    )
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="applied_change_tags",
        verbose_name="Applied by",
    )
    applied_by_name = models.CharField(max_length=150, blank=True, default="")
    applied_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Revision tag"
        verbose_name_plural = "Revision tags"
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "tag"],
                name="uniq_revision_tag",
            ),
        ]
        indexes = [
            models.Index(fields=["tag", "revision"], name="idx_revision_tag_lookup"),
        ]

    def __str__(self) -> str:
        """Return the tag name and revision id."""
        return f"{self.tag_id}:revision {self.revision_id}"
