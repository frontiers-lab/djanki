"""Shared constants for the core app."""

from django.db import models


class ContentModel(models.TextChoices):
    """Supported content models for a revision slot."""

    MARKDOWN = "markdown", "Markdown"
    WIKITEXT = "wikitext", "Wikitext"
    TEXT = "text", "Plain text"
    JSON = "json", "JSON"
    CSS = "css", "CSS"
    JS = "js", "JavaScript"


TEXTUAL_CONTENT_MODELS = (
    ContentModel.MARKDOWN,
    ContentModel.WIKITEXT,
    ContentModel.TEXT,
)
"""Content models rendered as prose (markdown, wikitext or plain text)."""

CODE_CONTENT_MODELS = (
    ContentModel.JSON,
    ContentModel.CSS,
    ContentModel.JS,
)
"""Content models stored verbatim as code or structured text and rendered escaped."""

MAIN_CONTENT_MODELS = (*TEXTUAL_CONTENT_MODELS, *CODE_CONTENT_MODELS)
"""Content models accepted for a page's main slot."""

CONTENT_MODEL_PERMISSION_REQUIRED = CODE_CONTENT_MODELS
"""Models that need ``core.edit_content_model`` when a new page selects them.

Markdown, wikitext and text stay freely selectable so existing clients keep the
MediaWiki-compatible behaviour. CSS, JS and JSON are code-like content and follow
MediaWiki's ``editcontentmodel`` right.
"""

CODE_CONTENT_MODEL_LABELS = {
    str(ContentModel.JSON): "JSON",
    str(ContentModel.CSS): "CSS",
    str(ContentModel.JS): "JavaScript",
}
"""Human-readable labels for the escaped code renderer."""


class SlotRole(models.TextChoices):
    """Well-known revision slot roles."""

    MAIN = "main", "Main"
    PROPERTIES = "properties", "Properties"


class ProtectionLevel(models.TextChoices):
    """Page protection levels."""

    OPEN = "open", "Open"
    AUTOCONFIRMED = "autoconfirmed", "Autoconfirmed"
    SYSOP = "sysop", "Sysop"


class ProtectionAction(models.TextChoices):
    """Page actions that can be protected."""

    EDIT = "edit", "Edit"
    MOVE = "move", "Move"
    DELETE = "delete", "Delete"
    CREATE = "create", "Create"


class MergeProposalStatus(models.TextChoices):
    """Lifecycle states of an auto-generated paragraph merge proposal."""

    PENDING = "pending", "Pending review"
    APPLIED = "applied", "Applied"
    REJECTED = "rejected", "Rejected"
    WITHDRAWN = "withdrawn", "Withdrawn"


class MergeChangeType(models.TextChoices):
    """Kinds of paragraph change recorded in a merge proposal item."""

    MODIFIED = "modified", "Modified"
    INSERTED = "inserted", "Inserted"
    DELETED = "deleted", "Deleted"


class MergeDecision(models.TextChoices):
    """Per-paragraph review decision on a merge proposal item."""

    PENDING = "pending", "Pending"
    ADOPTED = "adopted", "Adopted"
    REJECTED = "rejected", "Rejected"


# Paragraph editing locks: claim TTL defaults and the hard ceiling accepted from
# clients. Expired locks are voided lazily on the next read or claim.
PARAGRAPH_LOCK_DEFAULT_TTL_SECONDS = 900
PARAGRAPH_LOCK_MAX_TTL_SECONDS = 3600
