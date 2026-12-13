"""Domain exceptions for user and block operations."""

from apps.core.exceptions import DomainError


class UserNotFound(DomainError):
    """The requested user does not exist."""

    code = "user_not_found"
    http_status = 404
    default_message = "User not found"


class BotCredentialNotFound(DomainError):
    """The requested bot credential does not exist."""

    code = "bot_credential_not_found"
    http_status = 404
    default_message = "Bot credential not found"


class InvalidBlock(DomainError):
    """A block request is invalid."""

    code = "invalid_block"
    http_status = 400
    default_message = "Invalid block"


class BlockNotFound(DomainError):
    """The requested block row does not exist."""

    code = "block_not_found"
    http_status = 404
    default_message = "Block not found"


class InvalidRegistration(DomainError):
    """A self-service registration request cannot be satisfied."""

    code = "invalid_registration"
    http_status = 400
    default_message = "Registration is not available"


class UsernameBlacklisted(InvalidRegistration):
    """The requested account name matches the username blacklist."""

    code = "username_blacklisted"
    http_status = 400
    default_message = "That username is not allowed on this wiki"


class InvalidPreferences(DomainError):
    """A preference value is outside the accepted set or range."""

    code = "invalid_preferences"
    http_status = 400
    default_message = "Invalid preference"


class InvalidUserRights(DomainError):
    """A user-rights change is not permitted."""

    code = "invalid_user_rights"
    http_status = 400
    default_message = "Invalid user-rights change"


class InvalidUserRename(DomainError):
    """An account rename request is invalid or not permitted."""

    code = "invalid_user_rename"
    http_status = 400
    default_message = "Invalid account rename"


class TOTPNotStarted(DomainError):
    """No second-factor enrollment exists for the account."""

    code = "totp_not_started"
    http_status = 400
    default_message = "Start setting up two-factor authentication first"


class TOTPAlreadyEnabled(DomainError):
    """The account already has a confirmed second factor."""

    code = "totp_already_enabled"
    http_status = 400
    default_message = "Two-factor authentication is already enabled"


class TOTPNotEnabled(DomainError):
    """The account has no confirmed second factor to change or remove."""

    code = "totp_not_enabled"
    http_status = 400
    default_message = "Two-factor authentication is not enabled"


class InvalidTOTPCode(DomainError):
    """A submitted authenticator or recovery code was rejected."""

    code = "invalid_totp_code"
    http_status = 400
    default_message = "That authentication code is not correct"


class InvalidTOTPPassword(DomainError):
    """Password re-entry for a second-factor change was wrong."""

    code = "invalid_totp_password"
    http_status = 400
    default_message = "That is not your current password"


class EmailUnavailable(DomainError):
    """Email is disabled or no usable address/backend is configured."""

    code = "email_unavailable"
    http_status = 400
    default_message = "Email is not available"


class InvalidEmailToken(DomainError):
    """A confirmation or reset token is malformed, expired or already used."""

    code = "invalid_email_token"
    http_status = 400
    default_message = "That email link is invalid or has expired"


class WatchNotFound(DomainError):
    """The caller has no watch row for the requested page."""

    code = "watch_not_found"
    http_status = 404
    default_message = "That page is not on your watchlist"


class InvalidWatchExpiry(DomainError):
    """A watchlist expiry is in the past or otherwise unusable."""

    code = "invalid_watch_expiry"
    http_status = 400
    default_message = "Watch expiry must be in the future"
