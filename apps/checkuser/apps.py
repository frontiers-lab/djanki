"""CheckUser app configuration."""

from django.apps import AppConfig


class CheckUserConfig(AppConfig):
    """Register the operation-hook recorder and the sign-in signal."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.checkuser"
    verbose_name = "CheckUser"

    def ready(self) -> None:
        """Wire the event recorder into the existing service boundaries."""
        from apps.checkuser.services import record_operation_event
        from apps.core.hooks import register_hook

        register_hook("operation", "checkuser.record", record_operation_event)
        from . import signals  # noqa: F401 - importing registers the receiver
