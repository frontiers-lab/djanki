"""Application configuration for the notification centre."""

from django.apps import AppConfig


class EchoConfig(AppConfig):
    """Wire the in-app notification hooks at existing service boundaries."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.echo"
    verbose_name = "Notifications"

    def ready(self) -> None:
        """Register notification handlers on the typed hook registry."""
        from apps.core.hooks import register_hook

        from apps.echo import hooks

        register_hook(
            "revision.after_create",
            "echo.watch_revision",
            hooks.on_revision_created,
        )
        register_hook("page.patrolled", "echo.patrol", hooks.on_patrol)
        register_hook("block.create", "echo.block", hooks.on_block)
        register_hook("rollback.perform", "echo.rollback", hooks.on_rollback)
