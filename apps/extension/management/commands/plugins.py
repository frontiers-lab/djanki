"""List loaded plugins and hook implementations."""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.extension.plugins import plugin_summary
from common.hooks import hook_registry


class Command(BaseCommand):
    """Report the plugin manifest and the process-wide hook registry."""

    help = "List loaded plugins, their manifests and registered hook implementations."

    def add_arguments(self, parser) -> None:
        """Add output-format and health-check flags."""
        parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
        parser.add_argument(
            "--hooks",
            action="store_true",
            help="List every declared hook spec and its implementations.",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            help=(
                "Exit non-zero on a disabled/failed plugin or any hook contract "
                "problem (unknown spec, bad signature, wrong kind, duplicate "
                "registration or missing required provider)."
            ),
        )

    def handle(self, *args, **options) -> None:
        """Print the requested report and optionally fail on plugin errors."""
        summary = plugin_summary()
        if options["check"]:
            problems = self._problems(summary)
            if problems:
                for problem in problems:
                    self.stderr.write(problem)
                raise CommandError(f"Hook/plugin validation failed with {len(problems)} problem(s)")

        hooks = self._hooks() if options["hooks"] else []
        if options["json"]:
            payload = {"plugins": summary, "hooks": hooks}
            self.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2))
            return

        if not summary:
            self.stdout.write("No plugins are loaded.")
        for entry in summary:
            state = "enabled" if entry["enabled"] else "disabled"
            self.stdout.write(
                f"{entry['name']} {entry['version']} [{state}; {entry['source']}] "
                f"({len(entry['implementations'])} hook implementations)"
            )
            if entry["description"]:
                self.stdout.write(f"  {entry['description'].strip()}")
            if entry["requires"]:
                self.stdout.write(f"  requires: {', '.join(entry['requires'])}")
            if entry["error"]:
                self.stdout.write(f"  error: {entry['error']}")

        if options["hooks"]:
            self.stdout.write("")
            for hook in hooks:
                self.stdout.write(_format_hook_header(hook))
                self.stdout.write(_format_hook_signature(hook))
                for implementation in hook["implementations"]:
                    self.stdout.write(
                        f"  {implementation['priority']:+d} "
                        f"{implementation['plugin']}/{implementation['name']}"
                        f" [{implementation['sequence']}]"
                    )

    @staticmethod
    def _problems(summary: list[dict[str, Any]]) -> list[str]:
        """Return every plugin or hook-contract problem found by ``--check``."""
        problems: list[str] = []
        for entry in summary:
            if not entry["enabled"]:
                problems.append(f"plugin {entry['name']!r} is disabled")
            if entry["error"]:
                problems.append(f"plugin {entry['name']!r} failed: {entry['error']}")
        for diagnostic in hook_registry.validate():
            problems.append(f"hook {diagnostic.spec!r} [{diagnostic.code}]: {diagnostic.message}")
        return problems

    @staticmethod
    def _hooks() -> list[dict[str, Any]]:
        """Return every spec with its ordered implementations and typed metadata."""
        report: list[dict[str, Any]] = []
        for spec_name in hook_registry.spec_names():
            spec = hook_registry.get_spec(spec_name)
            report.append(
                {
                    "name": spec.name,
                    "kind": spec.kind.value,
                    "description": spec.description,
                    "since": spec.since,
                    "error_policy": spec.error_policy.value,
                    "requires_provider": spec.requires_provider,
                    "parameters": [
                        {
                            "name": parameter,
                            "description": spec.parameter_docs.get(parameter, ""),
                        }
                        for parameter in spec.parameters
                    ],
                    "return_type": spec.return_type_name,
                    "return_description": spec.return_description,
                    "implementations": [
                        {
                            "name": implementation.name,
                            "plugin": implementation.plugin,
                            "priority": implementation.priority,
                            "sequence": implementation.sequence,
                            "declared_kind": (
                                implementation.declared_kind.value
                                if implementation.declared_kind is not None
                                else None
                            ),
                        }
                        for implementation in hook_registry.implementations(spec_name)
                    ],
                }
            )
        return report


def _format_hook_header(hook: dict[str, Any]) -> str:
    """Return the first ``--hooks`` line for one spec."""
    flags = " (requires provider)" if hook["requires_provider"] else ""
    return (
        f"{hook['name']} ({hook['kind']}) — {hook['description']}{flags} "
        f"[error policy: {hook['error_policy']}; since {hook['since']}]"
    )


def _format_hook_signature(hook: dict[str, Any]) -> str:
    """Return the argument/return documentation line for one spec."""
    parameters = hook["parameters"]
    if parameters:
        rendered = ", ".join(
            f"{item['name']}: {item['description']}" if item["description"] else item["name"]
            for item in parameters
        )
    else:
        rendered = "none"
    return f"  args: {rendered}; returns: {hook['return_type']} — {hook['return_description']}"
