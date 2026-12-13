"""File metadata and immutable upload-version models."""

from django.conf import settings
from django.db import models
from django.db.models import Q


class File(models.Model):
    """Metadata for an uploaded file."""

    title = models.CharField(max_length=255)
    namespace = models.PositiveSmallIntegerField(default=6)
    storage_key = models.CharField(max_length=512, unique=True)
    original_name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=127, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    exif = models.CharField(max_length=4000, blank=True, default="")
    sha1 = models.CharField(max_length=40, db_index=True)
    revision_count = models.PositiveIntegerField(default=0)
    current_revision = models.ForeignKey(
        "FileRevision",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="current_for_files",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_files",
    )
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "File"
        verbose_name_plural = "Files"
        permissions = [
            ("upload_file", "Can upload files"),
            ("move_file", "Can move files"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["namespace", "title"],
                condition=Q(is_deleted=False),
                name="uniq_active_file_title",
            ),
        ]

    def __str__(self):
        """Return the file title."""
        return self.title


class FileRevision(models.Model):
    """Immutable metadata and storage reference for one uploaded file version."""

    file = models.ForeignKey(
        File,
        on_delete=models.CASCADE,
        related_name="revisions",
    )
    revision_number = models.PositiveIntegerField()
    storage_key = models.CharField(max_length=512, unique=True)
    original_name = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=127, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    width = models.PositiveIntegerField(null=True, blank=True)
    height = models.PositiveIntegerField(null=True, blank=True)
    exif = models.CharField(max_length=4000, blank=True, default="")
    sha1 = models.CharField(max_length=40, db_index=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="file_revisions",
    )
    comment = models.CharField(max_length=500, blank=True, default="")
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "File revision"
        verbose_name_plural = "File revisions"
        ordering = ["-revision_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["file", "revision_number"],
                name="uniq_file_revision_number",
            ),
        ]

    def __str__(self):
        """Return the file title and revision number."""
        return f"{self.file.title} (r{self.revision_number})"
