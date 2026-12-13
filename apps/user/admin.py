"""User admin registration."""

from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin

from apps.core.exceptions import DomainError
from apps.user.models import (
    ApiToken,
    AuthEvent,
    Block,
    BotCredential,
    GroupGrant,
    UserPreferences,
    UserSession,
    UserTOTP,
    WikiUser,
)
from apps.user.services.accounts import soft_delete_user
from common.admin import ReadOnlyAdmin


@admin.register(WikiUser)
class WikiUserAdmin(UserAdmin):
    """Expose wiki-specific user fields in the standard user admin."""

    fieldsets = tuple(UserAdmin.fieldsets or ()) + (
        (
            "Wiki profile",
            {
                "fields": (
                    "phone",
                    "real_name",
                    "email_confirmed_at",
                    "is_deleted",
                )
            },
        ),
    )
    list_display = (
        "username",
        "email",
        "real_name",
        "is_staff",
        "is_blocked_now",
        "is_deleted",
    )
    actions = ["soft_delete_selected"]
    readonly_fields = ("is_deleted",)

    @admin.display(boolean=True, description="Blocked now")
    def is_blocked_now(self, obj):
        """Return whether the user has an active block."""
        return obj.is_currently_blocked

    @admin.action(description="Soft-delete selected accounts and revoke credentials")
    def soft_delete_selected(self, request, queryset):
        """Run the transactional soft-deletion service for each selected account."""
        deleted = 0
        for target in queryset:
            try:
                soft_delete_user(user=target, actor=request.user, reason="admin action")
            except DomainError as exc:
                self.message_user(request, f"{target}: {exc.message}", level=messages.ERROR)
            else:
                deleted += 1
        self.message_user(request, f"Soft-deleted {deleted} account(s).")


@admin.register(Block)
class BlockAdmin(ReadOnlyAdmin):
    """Read-only block history; block/unblock through services."""

    list_display = (
        "id",
        "target",
        "blocked_by_name",
        "reason",
        "start_at",
        "expires_at",
        "unblocked_at",
        "autoblock",
        "soft",
        "no_create",
    )
    list_filter = ("autoblock", "soft", "no_create", "is_deleted")
    search_fields = ("target__username", "blocked_by_name", "reason", "unblock_reason")
    readonly_fields = (
        "target",
        "blocked_by",
        "blocked_by_name",
        "reason",
        "start_at",
        "expires_at",
        "unblocked_at",
        "unblocked_by",
        "unblocked_by_name",
        "unblock_reason",
        "autoblock",
        "autoblock_source",
        "soft",
        "no_create",
        "is_deleted",
        "created_at",
    )


@admin.register(UserPreferences)
class UserPreferencesAdmin(admin.ModelAdmin):
    """Allow staff to inspect and correct stored preferences."""

    list_display = ("user", "language", "timezone", "rc_days", "rc_limit", "updated_at")
    search_fields = ("user__username",)
    raw_id_fields = ("user",)


@admin.register(GroupGrant)
class GroupGrantAdmin(ReadOnlyAdmin):
    """Read-only grant history; grants change through the rights service."""

    list_display = (
        "user",
        "group",
        "granted_by_name",
        "granted_at",
        "expires_at",
        "revoked_at",
    )
    list_filter = ("group", "revoked_at", "expires_at")
    search_fields = ("user__username", "granted_by_name", "revoked_by_name", "reason")
    readonly_fields = (
        "user",
        "group",
        "granted_by",
        "granted_by_name",
        "granted_at",
        "expires_at",
        "reason",
        "revoked_at",
        "revoked_by",
        "revoked_by_name",
        "revoke_reason",
    )


@admin.register(UserSession)
class UserSessionAdmin(ReadOnlyAdmin):
    """Read-only device projection; the session key is never displayed."""

    list_display = ("user", "device", "ip_address", "last_seen_at", "expires_at", "revoked_at")
    list_filter = ("revoked_at",)
    search_fields = ("user__username", "device", "ip_address")
    exclude = ("session_key",)


@admin.register(UserTOTP)
class UserTOTPAdmin(ReadOnlyAdmin):
    """Read-only second-factor status; the secret and code digests stay hidden."""

    list_display = ("user", "confirmed_at", "recovery_codes_remaining", "last_used_step")
    list_filter = ("confirmed_at",)
    search_fields = ("user__username",)
    exclude = ("secret", "recovery_code_hashes")


@admin.register(ApiToken)
class ApiTokenAdmin(ReadOnlyAdmin):
    """Read-only token metadata; the plaintext key is never displayed."""

    list_display = ("user", "label", "created_at", "expires_at", "last_used_at", "revoked_at")
    list_filter = ("revoked_at",)
    search_fields = ("user__username", "label")
    exclude = ("key",)


@admin.register(AuthEvent)
class AuthEventAdmin(ReadOnlyAdmin):
    """Read-only private auth audit trail."""

    list_display = ("created_at", "event", "user", "username", "device", "ip_address")
    list_filter = ("event",)
    search_fields = ("user__username", "username", "device", "ip_address")
    exclude = ("identifier_hash",)


@admin.register(BotCredential)
class BotCredentialAdmin(ReadOnlyAdmin):
    """Read-only credential metadata; plaintext secrets are never displayed."""

    list_display = ("credential_id", "user", "name", "created_at", "expires_at", "revoked_at")
    list_filter = ("revoked_at", "expires_at")
    search_fields = ("user__username", "name")
    readonly_fields = (
        "credential_id",
        "user",
        "name",
        "password_hash",
        "created_by",
        "created_at",
        "expires_at",
        "revoked_at",
        "last_used_at",
    )
