"""Admin registration for notification records."""

from django.contrib import admin

from apps.echo.models import Notification, NotificationPreference, Thanks
from common.admin import ReadOnlyAdmin


@admin.register(Notification)
class NotificationAdmin(ReadOnlyAdmin):
    """Inspect notifications without editing projection rows."""

    list_display = ("recipient", "notification_type", "title", "read_at", "created_at")
    list_filter = ("notification_type", "read_at")
    search_fields = ("recipient__username", "title", "body")


@admin.register(NotificationPreference)
class NotificationPreferenceAdmin(admin.ModelAdmin):
    """Edit the per-account in-app switch."""

    list_display = ("user", "in_app", "updated_at")
    search_fields = ("user__username",)


@admin.register(Thanks)
class ThanksAdmin(ReadOnlyAdmin):
    """Inspect recorded thanks."""

    list_display = ("revision", "actor", "created_at")
    search_fields = ("actor__username",)
