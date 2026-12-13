"""Domain failures raised by the abuse-filter subsystem."""

from __future__ import annotations

from apps.core.exceptions import ContentValidationError


class AbuseFilterError(ContentValidationError):
    """Base class for a rejected filter definition or rule expression."""

    code = "abuse_filter_error"
    http_status = 400
    default_message = "Invalid abuse filter"


class AbuseRuleSyntaxError(AbuseFilterError):
    """A rule expression is not valid in the documented filter language."""

    code = "invalid_abuse_rule"
    default_message = "The abuse rule is not valid"


class AbuseActionError(AbuseFilterError):
    """A filter declares an action or tag that cannot be applied."""

    code = "invalid_abuse_actions"
    default_message = "The abuse filter actions are not valid"


class AbuseFilterBlocked(ContentValidationError):
    """A matched filter with the ``block`` action refused the revision.

    The exception subclasses :class:`~apps.core.exceptions.ContentValidationError`
    so every existing browser and REST error handler already renders it as an
    ordinary expected failure. ``details`` names the blocking filters and the
    matched rule so callers can present or audit the decision.
    """

    code = "abuse_filter_blocked"
    http_status = 403
    default_message = "This edit was blocked by an abuse filter"


__all__ = [
    "AbuseActionError",
    "AbuseFilterBlocked",
    "AbuseFilterError",
    "AbuseRuleSyntaxError",
]
