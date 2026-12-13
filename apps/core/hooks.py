"""Domain-facing hook façade over the shared typed hook registry.

Core services emit lifecycle events through :func:`emit_operation`; the older
``register_hook`` API remains as a compatibility layer for in-tree apps and for
third-party code written before the typed plugin host existed. New code should use
``apps.extension.plugins`` (the plugin API) or the ``hook_registry`` directly.
"""

from __future__ import annotations

from typing import Any
from collections.abc import Callable

from common.hooks import (
    BUILTIN_SPECS,
    ErrorPolicy,
    HookDiagnostic,
    HookError,
    HookKind,
    HookRegistrationError,
    HookRegistry,
    HookResultError,
    HookSpec,
    HookVeto,
    UnknownHookError,
    apply_filters,
    emit,
    first_result,
    hook_registry,
)

Hook = Callable[..., object]

HOOK_NAMES = frozenset(spec.name for spec in BUILTIN_SPECS if spec.kind is HookKind.ACTION)
"""Backwards-compatible set of action hook names."""


def register_hook(hook_name: str, registration_name: str, callback: Hook) -> None:
    """Register or replace one named handler for a documented action hook.

    This is the pre-plugin API. It delegates to the typed registry with the
    ``legacy`` plugin label and the default priority, so in-tree hooks and plugins
    run through one deterministic ordering.
    """
    hook_registry.register(
        hook_name,
        registration_name,
        callback,
        plugin="legacy",
    )


def unregister_hook(hook_name: str, registration_name: str) -> bool:
    """Remove a named hook registration, returning whether one existed."""
    return hook_registry.unregister(hook_name, registration_name)


def dispatch_hook(hook_name: str, **context: Any) -> None:
    """Run registered handlers synchronously in priority and registration order."""
    hook_registry.emit(hook_name, **context)


def registered_hooks() -> dict[str, tuple[str, ...]]:
    """Return registered handler names by hook point for diagnostics."""
    registered: dict[str, tuple[str, ...]] = {}
    for spec_name in hook_registry.spec_names():
        spec = hook_registry.get_spec(spec_name)
        if spec.kind is not HookKind.ACTION:
            continue
        names = tuple(
            implementation.name for implementation in hook_registry.implementations(spec_name)
        )
        if names:
            registered[spec_name] = names
    return registered


def emit_operation(
    event: str,
    *,
    target_type: str,
    target_id: int | None,
    actor,
    target_title: str = "",
    reason: str = "",
    details: dict[str, object] | None = None,
) -> None:
    """Dispatch a lifecycle hook and its unified operation-log event."""
    context = {
        "event": event,
        "target_type": target_type,
        "target_id": target_id,
        "actor": actor,
        "target_title": target_title,
        "reason": reason,
        "details": details or {},
    }
    dispatch_hook(event, **context)
    dispatch_hook("operation", **context)


__all__ = [
    "HOOK_NAMES",
    "ErrorPolicy",
    "Hook",
    "HookDiagnostic",
    "HookError",
    "HookKind",
    "HookRegistrationError",
    "HookRegistry",
    "HookResultError",
    "HookSpec",
    "HookVeto",
    "UnknownHookError",
    "apply_filters",
    "dispatch_hook",
    "emit",
    "emit_operation",
    "first_result",
    "hook_registry",
    "register_hook",
    "registered_hooks",
    "unregister_hook",
]
