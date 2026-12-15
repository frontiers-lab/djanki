"""Bot credential provisioning and revocation services."""

from __future__ import annotations

import secrets

from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.core.exceptions import ContentValidationError
from apps.core.permissions import require
from apps.user.models import BotCredential, WikiUser
from apps.user.exceptions import BotCredentialNotFound
from apps.user.services import audit


def list_bot_credentials(user: WikiUser) -> QuerySet[BotCredential]:
    """Return one owner's credentials newest first, without touching their hashes."""
    return BotCredential.objects.filter(user=user).order_by("-created_at", "-pk")


def create_bot_credential(
    *,
    user: WikiUser,
    actor,
    name: str,
    expires_at=None,
) -> tuple[BotCredential, str]:
    """Create a bot credential and return its secret once alongside its record."""
    if getattr(actor, "pk", None) != user.pk:
        require(actor, "change_user_rights")
    if not user.has_perm("user.bot"):
        raise ContentValidationError("Bot credentials require the user.bot permission")
    if not user.is_active or user.is_deleted:
        raise ContentValidationError("Bot credentials require an active user")
    if not name.strip():
        raise ContentValidationError("A credential name is required")
    if expires_at is not None and expires_at <= timezone.now():
        raise ContentValidationError("expires_at must be in the future")
    secret = secrets.token_urlsafe(32)
    try:
        with transaction.atomic():
            existing = (
                BotCredential.objects.select_for_update()
                .filter(user=user, name=name.strip())
                .first()
            )
            if existing is not None and not existing.is_active:
                # Free the name for reuse while keeping the old row for audit.
                suffix = f" (inactive {existing.pk})"
                existing.name = (existing.name[: 80 - len(suffix)] + suffix).strip()
                existing.save(update_fields=["name"])
            credential = BotCredential(
                user=user,
                name=name.strip(),
                created_by=actor,
                expires_at=expires_at,
            )
            credential.set_secret(secret)
            credential.save()
    except IntegrityError as exc:
        raise ContentValidationError("A credential with this name already exists") from exc
    audit.record_auth_event(
        event=audit.EVENT_BOT_CREDENTIAL_CREATED,
        user=user,
        identifier=user.get_username(),
        details={"credential_id": str(credential.credential_id), "name": credential.name},
    )
    return credential, secret


def revoke_bot_credential(*, credential_id, actor) -> BotCredential:
    """Revoke one active credential without changing its stored password hash."""
    with transaction.atomic():
        try:
            credential = BotCredential.objects.select_for_update().get(credential_id=credential_id)
        except BotCredential.DoesNotExist as exc:
            raise BotCredentialNotFound(details={"credential_id": str(credential_id)}) from exc
        if getattr(actor, "pk", None) != credential.user_id:
            require(actor, "change_user_rights")
        if credential.revoked_at is None:
            credential.revoked_at = timezone.now()
            credential.save(update_fields=["revoked_at"])
            audit.record_auth_event(
                event=audit.EVENT_BOT_CREDENTIAL_REVOKED,
                user=credential.user,
                identifier=credential.user.get_username(),
                details={"credential_id": str(credential.credential_id)},
            )
    return credential
