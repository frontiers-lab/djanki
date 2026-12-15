"""Private authentication audit events and identifier-keyed throttling.

Rows in :class:`apps.user.models.AuthEvent` are deliberately private: they may
carry IP addresses and device labels, so they are never mirrored into the public
``OperationLog``. The helpers here write those rows and answer the throttling
questions used by the sign-in and password-reset views.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.user.models import AuthEvent, WikiUser

logger = logging.getLogger(__name__)

EVENT_LOGIN = "auth.login"
EVENT_LOGIN_FAILED = "auth.login_failed"
EVENT_LOGIN_THROTTLED = "auth.login_throttled"
EVENT_LOGOUT = "auth.logout"
EVENT_SESSION_EXPIRED = "auth.session_expired"
EVENT_SESSION_REVOKED = "auth.session_revoked"
EVENT_SESSIONS_REVOKED = "auth.sessions_revoked"
EVENT_PASSWORD_CHANGED = "auth.password_changed"
EVENT_PASSWORD_RESET_REQUESTED = "auth.password_reset_requested"
EVENT_PASSWORD_RESET_THROTTLED = "auth.password_reset_throttled"
EVENT_TOKEN_CREATED = "auth.token_created"
EVENT_TOKEN_REVOKED = "auth.token_revoked"
EVENT_TOKEN_ROTATED = "auth.token_rotated"
EVENT_BOT_CREDENTIAL_CREATED = "auth.bot_credential_created"
EVENT_BOT_CREDENTIAL_REVOKED = "auth.bot_credential_revoked"
EVENT_TOTP_ENROLLED = "auth.totp_enrolled"
EVENT_TOTP_DISABLED = "auth.totp_disabled"
EVENT_TOTP_RECOVERY_REGENERATED = "auth.totp_recovery_regenerated"
EVENT_NEW_DEVICE_NOTIFIED = "auth.new_device_notified"
EVENT_ACCOUNT_DELETED = "auth.account_deleted"
EVENT_ACCOUNT_CREATED_BY_ADMIN = "auth.account_created_by_admin"

# Mirrors of the AuthEvent field limits; PostgreSQL rejects longer values.
_USERNAME_MAX_LENGTH = 150
_USER_AGENT_MAX_LENGTH = 512
_DEVICE_MAX_LENGTH = 120


def _identifier_hash(identifier: str) -> str:
    """Return the throttle key for *identifier*, or ``""`` when it is empty."""
    if not identifier:
        return ""
    return hashlib.sha256(identifier.casefold().encode()).hexdigest()


def record_auth_event(
    *,
    event: str,
    user: WikiUser | None = None,
    username: str = "",
    identifier: str = "",
    ip_address: str | None = None,
    user_agent: str = "",
    device: str = "",
    details: dict | None = None,
) -> AuthEvent:
    """Create one private audit row, never raising to the caller.

    ``identifier`` is hashed before it reaches the database so throttle counting
    never stores or scans raw usernames or e-mail addresses. The raw value is
    kept only as the human-readable ``username`` label when ``username`` is
    omitted. A failed write is rolled back to a savepoint, logged and returned
    as an unsaved instance: whether auditing failure should abort the
    surrounding request is the caller's decision, not this function's.
    """
    row = AuthEvent(
        event=event,
        user=user,
        username=(username or identifier)[:_USERNAME_MAX_LENGTH],
        identifier_hash=_identifier_hash(identifier),
        ip_address=ip_address,
        user_agent=user_agent[:_USER_AGENT_MAX_LENGTH],
        device=device[:_DEVICE_MAX_LENGTH],
        details=details or {},
    )
    try:
        with transaction.atomic():
            row.save()
    except Exception:  # noqa: BLE001 - auditing must never break the request path
        logger.exception("Failed to record auth event %s", event)
    return row


def auth_event_count(*, event: str, identifier: str, since: datetime) -> int:
    """Count *event* rows for *identifier* created at or after *since*."""
    return AuthEvent.objects.filter(
        event=event,
        identifier_hash=_identifier_hash(identifier),
        created_at__gte=since,
    ).count()


def is_login_throttled(identifier: str, *, now: datetime | None = None) -> bool:
    """Return whether *identifier* has hit the failed-sign-in limit in the window."""
    now = now or timezone.now()
    since = now - timedelta(minutes=settings.DJANKI_LOGIN_FAILURE_WINDOW_MINUTES)
    failures = auth_event_count(event=EVENT_LOGIN_FAILED, identifier=identifier, since=since)
    return failures >= settings.DJANKI_LOGIN_FAILURE_LIMIT


def is_password_reset_throttled(identifier: str, *, now: datetime | None = None) -> bool:
    """Return whether *identifier* has hit the hourly password-reset request limit."""
    now = now or timezone.now()
    requests = auth_event_count(
        event=EVENT_PASSWORD_RESET_REQUESTED,
        identifier=identifier,
        since=now - timedelta(hours=1),
    )
    return requests >= settings.DJANKI_PASSWORD_RESET_HOURLY_LIMIT
