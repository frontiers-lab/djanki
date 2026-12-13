"""Domain errors for the thanks action."""

from apps.core.exceptions import DomainError


class ThanksError(DomainError):
    """A thanks request cannot be satisfied."""

    code = "thanks_failed"
    http_status = 400
    default_message = "Thanks could not be recorded"


class CannotThankSelf(ThanksError):
    """An editor tried to thank their own revision."""

    code = "cannot_thank_self"
    http_status = 400
    default_message = "You cannot thank yourself"


class AlreadyThanked(ThanksError):
    """The same actor already thanked this revision."""

    code = "already_thanked"
    http_status = 409
    default_message = "You have already thanked this revision"


class AnonymousRevision(ThanksError):
    """The revision has no account to notify."""

    code = "anonymous_revision"
    http_status = 400
    default_message = "You cannot thank an anonymous revision"


class ThanksTargetHidden(ThanksError):
    """The revision is deleted or suppressed from the actor's view."""

    code = "thanks_target_hidden"
    http_status = 404
    default_message = "Revision not found"
