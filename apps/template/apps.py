from django.apps import AppConfig
from django.core import checks


def check_lua_runtime(app_configs, **kwargs):  # noqa: ANN001, ARG001
    """Warn when the optional Lua runtime is absent, so ``#invoke`` renders empty."""
    from apps.template.services.lua import LUPA_AVAILABLE

    if LUPA_AVAILABLE:
        return []
    return [
        checks.Warning(
            "The optional lupa package is not installed; {{#invoke}} modules render as empty text.",
            hint="Install the lua extra: uv sync --extra lua",
            id="template.W001",
        )
    ]


class TemplateConfig(AppConfig):
    name = "apps.template"

    def ready(self):
        """Register template bindings and cascade protection with core."""
        checks.register(check_lua_runtime, checks.Tags.compatibility)
        from apps.core.projections import (
            register_cascade_protection_resolver,
            register_projection_release,
            register_projection_sync,
            register_properties_enricher,
        )
        from apps.template.services.projections import (
            cascading_protection_levels,
            enrich_tracking_categories,
            release_template_bindings,
            sync_template_bindings,
        )

        register_properties_enricher("tracking_categories", enrich_tracking_categories)
        register_projection_sync("template_bindings", sync_template_bindings)
        register_projection_release("template_bindings", release_template_bindings)
        register_cascade_protection_resolver(
            "template_transclusion",
            cascading_protection_levels,
        )
