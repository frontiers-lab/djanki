from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.core"
    verbose_name = "Core"

    def ready(self):
        """Register the link projections and built-in job handlers."""
        from apps.core.projections import register_projection_sync
        from apps.core.services.jobs import PING_JOB, ping_job, register_job_handler
        from apps.core.services.links import sync_link_bindings

        register_projection_sync("link_bindings", sync_link_bindings)
        register_job_handler(PING_JOB, ping_job)
