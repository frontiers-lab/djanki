"""Interwiki prefix registry (the MediaWiki Interwiki map equivalent)."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower

PREFIX_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
"""Allowed interwiki prefix characters and length."""

LANGUAGE_PATTERN = r"^[A-Za-z0-9-]{0,16}$"
"""Allowed language tag characters and length."""


class InterwikiPrefix(models.Model):
    """One ``prefix:Target`` mapping to an external URL template.

    ``prefix`` is unique case-insensitively, so ``W`` and ``w`` are the same
    interwiki. ``url_template`` must be an absolute http(s) URL containing the
    ``$1`` placeholder; the renderer replaces it with the URL-quoted target.
    ``is_local`` and ``language`` are presentation metadata for the registry and
    do not change rendering: every registered prefix is an interwiki link.
    """

    prefix = models.CharField(max_length=64, verbose_name="Prefix")
    url_template = models.CharField(max_length=512, verbose_name="URL template")
    is_local = models.BooleanField(
        default=False,
        help_text="Marks a prefix that points at this wiki; links still render as interwiki.",
    )
    language = models.CharField(
        max_length=16,
        blank=True,
        default="",
        help_text="Optional language code shown in the registry.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Interwiki prefix"
        verbose_name_plural = "Interwiki prefixes"
        ordering = ["prefix"]
        constraints = [
            models.UniqueConstraint(Lower("prefix"), name="uniq_interwiki_prefix_lower"),
        ]

    def __str__(self) -> str:
        """Return the prefix and its URL template."""
        return f"{self.prefix}: {self.url_template}"

    def clean(self) -> None:
        """Validate the prefix and URL template for ``full_clean()`` callers."""
        from apps.core.exceptions import ContentValidationError
        from apps.core.services.interwiki import (
            validate_interwiki_language,
            validate_interwiki_prefix,
            validate_interwiki_url_template,
        )

        super().clean()
        errors: dict[str, str] = {}
        try:
            self.prefix = validate_interwiki_prefix(self.prefix)
        except ContentValidationError as exc:
            errors["prefix"] = exc.message
        try:
            self.url_template = validate_interwiki_url_template(self.url_template)
        except ContentValidationError as exc:
            errors["url_template"] = exc.message
        try:
            self.language = validate_interwiki_language(self.language)
        except ContentValidationError as exc:
            errors["language"] = exc.message
        if errors:
            raise ValidationError(errors)
