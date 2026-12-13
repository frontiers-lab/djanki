"""Domain exceptions with stable machine-readable codes."""

from __future__ import annotations


class DomainError(Exception):
    """Base class for expected domain failures."""

    code = "domain_error"
    http_status = 400
    default_message = "Domain error"

    def __init__(self, message: str | None = None, *, details: dict | None = None):
        self.message = message or self.default_message
        self.details = details or {}
        super().__init__(self.message)

    def as_dict(self) -> dict:
        """Return the API error envelope payload."""
        return {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class PermissionDenied(DomainError):
    """The current user may not perform the requested action."""

    code = "permission_denied"
    http_status = 403
    default_message = "Permission denied"


class PageNotFound(DomainError):
    """The requested page or title does not resolve to a page."""

    code = "page_not_found"
    http_status = 404
    default_message = "Page not found"


class RevisionNotFound(DomainError):
    """The requested revision does not exist."""

    code = "revision_not_found"
    http_status = 404
    default_message = "Revision not found"


class EditConflict(DomainError):
    """The edit was based on an outdated revision."""

    code = "edit_conflict"
    http_status = 409
    default_message = "The page changed since base_revid"


class TitleConflict(DomainError):
    """A desired title is already active on another page."""

    code = "title_conflict"
    http_status = 409
    default_message = "Title is already in use"


class InvalidTitle(DomainError):
    """A title failed normalization or validation."""

    code = "invalid_title"
    http_status = 400
    default_message = "Invalid title"


class TitleBlacklisted(InvalidTitle):
    """A page title matches the operator-configured title blacklist."""

    code = "title_blacklisted"
    http_status = 400
    default_message = "That title is blocked by the title blacklist"


class InvalidRevisionSlug(DomainError):
    """A revision lookup value is not a number or a valid slug."""

    code = "invalid_revision_slug"
    http_status = 400
    default_message = "Invalid revision slug"


class ContentValidationError(DomainError):
    """Content or properties failed validation."""

    code = "invalid_content"
    http_status = 400
    default_message = "Invalid content"


class SpamDetected(ContentValidationError):
    """New main-slot content contains an external URL on the spam blacklist."""

    code = "spam_detected"
    http_status = 400
    default_message = "External links matching the spam blacklist are not allowed"


class RevisionStateError(DomainError):
    """A revision is missing a required slot."""

    code = "invalid_revision_state"
    http_status = 500
    default_message = "Revision does not have the required slots"


class ContentHashCollision(DomainError):
    """Two different contents produced the same hash."""

    code = "content_hash_collision"
    http_status = 500
    default_message = "Content hash collision"


class RedirectLoop(DomainError):
    """A redirect chain is cyclic or too long."""

    code = "redirect_loop"
    http_status = 409
    default_message = "Redirect loop"


class ParserNotConfigured(DomainError):
    """No parser implementation is registered for wikitext."""

    code = "parser_not_configured"
    http_status = 500
    default_message = "No wikitext parser is installed"


class ParserServiceError(DomainError):
    """The remote parser service failed or broke its contract."""

    code = "parser_service_error"
    http_status = 502
    default_message = "The wikitext parser service failed"


class SearchServiceError(DomainError):
    """The remote search service failed or broke its contract."""

    code = "search_service_error"
    http_status = 502
    default_message = "The search service failed"


class IpBlocked(DomainError):
    """The request originates from an actively blocked IP or range."""

    code = "ip_blocked"
    http_status = 403
    default_message = "Your IP address is blocked"


class RateLimited(DomainError):
    """The actor exceeded a configured per-action rate limit."""

    code = "ratelimited"
    http_status = 429
    default_message = "Too many requests. Please try again later."


class ParagraphLocked(DomainError):
    """Another editor holds an active lock on a submitted paragraph."""

    code = "paragraph_locked"
    http_status = 409
    default_message = "One or more paragraphs are locked by another editor"


class MergeProposalNotFound(DomainError):
    """The requested merge proposal does not exist."""

    code = "merge_proposal_not_found"
    http_status = 404
    default_message = "Merge proposal not found"


class InvalidMergeProposalState(DomainError):
    """The merge proposal is not in a state that allows the operation."""

    code = "invalid_merge_proposal_state"
    http_status = 409
    default_message = "The merge proposal is not in a valid state for this operation"


class UnknownTag(DomainError):
    """A change tag name does not resolve to a registered tag."""

    code = "unknown_tag"
    http_status = 400
    default_message = "Unknown change tag"


class InactiveTag(DomainError):
    """A change tag exists but is not active for new applications."""

    code = "inactive_tag"
    http_status = 400
    default_message = "Change tag is not active"


class RollbackError(DomainError):
    """The requested rollback is not possible on the page's current history."""

    code = "rollback_error"
    http_status = 400
    default_message = "The edits cannot be rolled back"


class HookVetoed(DomainError):
    """A plugin listener refused the operation through ``HookVeto``.

    Services translate the exception before their ``transaction.atomic()`` block
    exits so callers see a regular domain error instead of the plugin exception.
    """

    code = "hook_vetoed"
    http_status = 400
    default_message = "The operation was refused by a plugin"


class ImportValidationError(ContentValidationError):
    """An imported XML document is malformed, unsafe or outside the safe subset."""

    code = "invalid_import"
    http_status = 400
    default_message = "Invalid import document"
