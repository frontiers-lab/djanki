"""Account creation for self-service registration."""

from __future__ import annotations

from django.contrib.auth.models import Group
from django.db import transaction

from apps.core.models import SiteConfig
from apps.core.permissions import require
from apps.core.services.blacklists import is_username_blacklisted
from apps.core.services.rate_limits import check_rate_limit
from apps.user.exceptions import InvalidRegistration, InvalidUserRights, UsernameBlacklisted
from apps.user.models import Block, BotCredential, WikiUser
from apps.user.services import audit
from apps.user.services.credentials import revoke_bot_credential
from apps.user.services.sessions import revoke_all_sessions
from apps.user.services.tokens import revoke_all_api_tokens

DEFAULT_GROUP = "user"
"""Group every self-service account joins so it holds ``core.read`` by default."""

MIN_PASSWORD_LENGTH = 8
"""Shortest password accepted at registration and in the change-password form.

Deliberately a policy of this service rather than of Django's validators, so the
browser and API accept the same minimum even when no email address is confirmed.
"""

MAX_USERNAME_LENGTH = 150


def validate_username(username: str, *, exclude_user: WikiUser | None = None) -> str:
    """Return a trimmed username after the shared account-name rules.

    Registration and renaming share these rules: the name must be non-empty, no
    longer than ``MAX_USERNAME_LENGTH``, and unique case-insensitively. ``exclude_user``
    lets a rename ignore the account being renamed when checking uniqueness.

    Raises:
        InvalidRegistration: If the name is empty, too long or already taken. Callers
            with a more specific error type translate the message.
    """
    clean_username = username.strip()
    if not clean_username:
        raise InvalidRegistration("Choose a username.")
    if len(clean_username) > MAX_USERNAME_LENGTH:
        raise InvalidRegistration("That username is too long.")
    if is_username_blacklisted(clean_username):
        raise UsernameBlacklisted("That username is not allowed on this wiki.")
    duplicates = WikiUser.objects.filter(username__iexact=clean_username)
    if exclude_user is not None and exclude_user.pk is not None:
        duplicates = duplicates.exclude(pk=exclude_user.pk)
    if duplicates.exists():
        raise InvalidRegistration("That username is already taken.")
    return clean_username


@transaction.atomic
def register_user(
    *, username: str, password: str, email: str = "", ip: str | None = None
) -> WikiUser:
    """Create an account when the site allows open registration.

    The new account joins the base ``user`` group, so it can read and edit right
    away instead of holding no permissions. The caller authenticates afterwards;
    this service never starts a session. Raises ``InvalidRegistration`` when
    registration is closed, the username is taken, the address carries a
    ``no-create`` block, or the password is shorter than ``MIN_PASSWORD_LENGTH``.
    A configured ``register`` rate limit is keyed by ``ip`` and raises
    :class:`apps.core.exceptions.RateLimited` before any account is created.
    """
    if not SiteConfig.get_solo().open_registration:
        raise InvalidRegistration("Registration is closed on this wiki.")
    check_rate_limit("register", None, request_ip=ip)
    if ip and Block.blocks_account_creation_for_ip(ip):
        raise InvalidRegistration("Account creation is blocked for this address.")
    clean_username = validate_username(username)
    if len(password) < MIN_PASSWORD_LENGTH:
        raise InvalidRegistration(
            f"Use at least {MIN_PASSWORD_LENGTH} characters for the password."
        )
    user = WikiUser.objects.create_user(
        username=clean_username,
        email=email.strip(),
        password=password,
    )
    # A bare account holds no permissions, so every read would be denied. New
    # self-service accounts start in the base group, mirroring MediaWiki.
    group, _ = Group.objects.get_or_create(name=DEFAULT_GROUP)
    user.groups.add(group)

    # A fresh wiki must not be locked out: the first live account becomes a
    # bureaucrat, so it can grant every later group. Existing wikis with users
    # but no bureaucrat use ``manage.py bootstrap_bureaucrat`` instead.
    from apps.user.services.rights import grant_group
    from apps.user.services.system_users import MAINTENANCE_USERNAME, get_system_user

    other_live = (
        WikiUser.objects.exclude(pk=user.pk).filter(is_deleted=False, is_active=True).exists()
    )
    has_bureaucrat = WikiUser.objects.filter(
        groups__name="bureaucrat",
        is_deleted=False,
        is_active=True,
    ).exists()
    if not other_live and not has_bureaucrat:
        grant_group(
            user=user,
            group_name="bureaucrat",
            granted_by=get_system_user(MAINTENANCE_USERNAME),
            reason="First account bootstrap",
        )
    return user


@transaction.atomic
def create_account_by_admin(*, actor, username: str, password: str, email: str = "") -> WikiUser:
    """Create an account on behalf of another person (issue #27).

    Requires ``user.change_user_rights``. Unlike self-service registration
    this works while open registration is closed and is not keyed to the
    caller's address, but the shared username rules (including the username
    blacklist) and the password minimum still apply. The new account joins
    the base ``user`` group; further groups go through the user-rights UI.
    The actor is recorded in the private auth audit trail.
    """
    require(actor, "change_user_rights")
    clean_username = validate_username(username)
    if len(password) < MIN_PASSWORD_LENGTH:
        raise InvalidRegistration(
            f"Use at least {MIN_PASSWORD_LENGTH} characters for the password."
        )
    user = WikiUser.objects.create_user(
        username=clean_username,
        email=email.strip(),
        password=password,
    )
    group, _ = Group.objects.get_or_create(name=DEFAULT_GROUP)
    user.groups.add(group)
    audit.record_auth_event(
        event=audit.EVENT_ACCOUNT_CREATED_BY_ADMIN,
        user=user,
        identifier=user.get_username(),
        details={"actor": actor.get_username()},
    )
    return user


@transaction.atomic
def soft_delete_user(*, user: WikiUser, actor, reason: str = "") -> WikiUser:
    """Disable an account and revoke every credential it holds.

    Requires ``user.change_user_rights``; self-deletion is rejected. Repeated
    calls are idempotent and return the already-deleted account.
    """
    if getattr(actor, "pk", None) == user.pk:
        raise InvalidUserRights("You cannot delete your own account")
    require(actor, "change_user_rights")
    if user.is_deleted:
        return user

    user.is_deleted = True
    user.save(update_fields=["is_deleted"])
    revoke_all_sessions(user, actor=actor, reason="account_deleted")
    revoke_all_api_tokens(user, reason="account_deleted")
    for credential in BotCredential.objects.filter(user=user, revoked_at__isnull=True):
        revoke_bot_credential(credential_id=credential.credential_id, actor=actor)
    audit.record_auth_event(
        event=audit.EVENT_ACCOUNT_DELETED,
        user=user,
        identifier=user.get_username(),
        details={"reason": reason, "actor": actor.get_username()},
    )
    return user
