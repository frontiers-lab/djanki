"""Modern plugin host: manifests, dependency ordering and typed hook registration.

A plugin is a Python object that declares who it is and registers implementations
against the shared hook contracts in :mod:`common.hooks`. Three loading paths exist:

* a Django app calls ``api.register(...)`` from its own ``AppConfig.ready()``;
* a deployment lists ``module:PluginClass`` in ``DJANKI_PLUGINS``;
* an installed package publishes a ``djanki.plugins`` entry point.

All three converge on the same registry, so priorities and failure policy are
uniform. Plugins are trusted deployment code — this is a process-local extension
mechanism, not a sandbox and not a way to load untrusted code at runtime.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string

from common.hooks import HookKind, HookRegistry, HookSpec, hook_registry

logger = logging.getLogger("djanki.plugins")

ENTRY_POINT_GROUP = "djanki.plugins"
"""Entry-point group that installed packages publish to contribute a plugin."""


class PluginError(Exception):
    """Base class for plugin loading and dependency errors."""


class PluginLoadError(PluginError):
    """A plugin target could not be imported or constructed."""


class PluginDependencyError(PluginError):
    """A plugin requires a plugin that is missing, disabled or cyclic."""


class PluginCapabilityError(PluginError):
    """A plugin asked for a hook contract that no application declares."""


@dataclass(frozen=True, slots=True)
class HookImplMarker:
    """Metadata attached to a method by :func:`hookimpl`."""

    spec: str
    name: str | None = None
    priority: int = 0
    kind: HookKind | str | None = None


def hookimpl(
    spec: str,
    *,
    name: str | None = None,
    priority: int = 0,
    kind: HookKind | str | None = None,
) -> Callable[[Callable[..., object]], Callable[..., object]]:
    """Mark a function or method as an implementation of ``spec``.

    The marker is inert until a plugin calls :meth:`PluginAPI.implementing`.
    ``kind`` optionally declares that the listener is an action, filter or
    first-result handler; the registry rejects a declaration that disagrees with
    the spec.
    """

    def decorate(callback: Callable[..., object]) -> Callable[..., object]:
        """Attach the marker to ``callback`` and return it unchanged."""
        setattr(callback, "__djanki_hookimpl__", HookImplMarker(spec, name, priority, kind))
        return callback

    return decorate


class Plugin:
    """Base class for a Djanki plugin.

    Subclasses normally override :meth:`setup` and call ``api.register`` or
    ``api.implementing(self)``. ``requires`` names other plugins that must be
    enabled; setup order is resolved topologically.
    """

    name: str = ""
    version: str = "0.1.0"
    description: str = ""
    requires: tuple[str, ...] = ()

    def setup(self, api: "PluginAPI") -> None:
        """Register this plugin's hook implementations. No-op by default."""
        return None


class FunctionPlugin(Plugin):
    """Adapter for entry points that expose a plain ``setup(api)`` function."""

    def __init__(self, name: str, setup: Callable[["PluginAPI"], None]) -> None:
        """Wrap ``setup`` under ``name`` with default manifest metadata."""
        self.name = name
        self.description = getattr(setup, "__doc__", "") or ""
        self._setup = setup

    def setup(self, api: "PluginAPI") -> None:
        """Call the wrapped function."""
        self._setup(api)


@dataclass
class PluginEntry:
    """Runtime state for one loaded plugin."""

    plugin: Plugin
    source: str
    enabled: bool = True
    setup: bool = False
    error: str | None = None
    implementations: list[tuple[str, str]] = field(default_factory=list)

    @property
    def name(self) -> str:
        """Return the manifest name."""
        return self.plugin.name

    @property
    def version(self) -> str:
        """Return the manifest version."""
        return self.plugin.version


class PluginAPI:
    """The registration surface handed to one plugin during ``setup``."""

    def __init__(self, plugin: Plugin, registry: HookRegistry) -> None:
        """Bind the API to ``plugin`` and the process-wide hook registry."""
        self.plugin = plugin
        self.registry = registry
        self._registered: list[tuple[str, str]] = []

    @property
    def registered(self) -> tuple[tuple[str, str], ...]:
        """Return the ``(spec, name)`` pairs registered so far."""
        return tuple(self._registered)

    def register(
        self,
        spec: str,
        callback: Callable[..., object],
        *,
        name: str | None = None,
        priority: int = 0,
        kind: HookKind | str | None = None,
    ) -> None:
        """Register one implementation, named after the plugin by default.

        ``kind`` is optional; when supplied it must match the spec's kind. The
        registry validates the callback signature and records rejected
        registrations for ``manage.py plugins --check``.
        """
        implementation_name = name or f"{self.plugin.name}.{callback.__name__}"
        self.registry.register(
            spec,
            implementation_name,
            callback,
            plugin=self.plugin.name,
            priority=priority,
            kind=kind,
        )
        self._registered.append((spec, implementation_name))

    def implementing(self, obj: object) -> None:
        """Register every method of ``obj`` decorated with ``@hookimpl``."""
        for attribute_name in dir(obj):
            if attribute_name.startswith("_"):
                continue
            attribute = getattr(obj, attribute_name)
            marker = getattr(attribute, "__djanki_hookimpl__", None)
            if not isinstance(marker, HookImplMarker):
                continue
            if not callable(attribute):
                raise PluginLoadError(
                    f"{attribute_name!r} is marked as a hook implementation but is not callable"
                )
            self.register(
                marker.spec,
                attribute,
                name=marker.name,
                priority=marker.priority,
                kind=marker.kind,
            )

    def require_spec(self, name: str) -> HookSpec:
        """Return a declared hook contract or fail with a clear error."""
        try:
            return self.registry.get_spec(name)
        except Exception as exc:  # UnknownHookError
            raise PluginCapabilityError(
                f"Plugin {self.plugin.name!r} requires unknown hook spec {name!r}"
            ) from exc


_LOADED: dict[str, PluginEntry] = {}
_LOAD_ORDER: list[str] = []


def register_plugin(plugin: Plugin, *, source: str = "app") -> PluginEntry:
    """Register a plugin manifest without setting it up yet.

    Re-registering the same name replaces the previous manifest, which keeps
    ``AppConfig.ready()`` idempotent under test settings overrides.
    """
    if not isinstance(plugin, Plugin):
        raise PluginLoadError("Plugins must be instances of apps.extension.plugins.Plugin")
    if not plugin.name.strip():
        raise PluginLoadError("A plugin manifest needs a non-empty name")
    entry = PluginEntry(plugin=plugin, source=source)
    _LOADED[plugin.name] = entry
    if plugin.name not in _LOAD_ORDER:
        _LOAD_ORDER.append(plugin.name)
    return entry


def registered_plugins() -> tuple[PluginEntry, ...]:
    """Return loaded plugin entries in load order."""
    return tuple(_LOADED[name] for name in _LOAD_ORDER if name in _LOADED)


def reset_plugins(registry: HookRegistry | None = None) -> None:
    """Unregister every plugin implementation and forget loaded manifests."""
    target = registry if registry is not None else hook_registry
    for entry in registered_plugins():
        for spec, implementation_name in entry.implementations:
            target.unregister(spec, implementation_name)
    _LOADED.clear()
    _LOAD_ORDER.clear()


def _configured_targets() -> list[tuple[str, Any]]:
    """Return ``(source, target)`` pairs from settings and entry points."""
    targets: list[tuple[str, Any]] = []
    for target in getattr(settings, "DJANKI_PLUGINS", []):
        if isinstance(target, str) and target.strip():
            targets.append(("settings", target.strip()))

    if getattr(settings, "DJANKI_PLUGIN_ENTRY_POINTS", True):
        for entry_point in _entry_points():
            targets.append(("entry-point", entry_point))
    return targets


def _entry_points() -> list[Any]:
    """Return the ``djanki.plugins`` entry points for the current environment."""
    try:
        discovered: Any = entry_points()
    except Exception:  # pragma: no cover - defensive for broken metadata
        logger.exception("Could not read installed entry points")
        return []
    if hasattr(discovered, "select"):
        return list(discovered.select(group=ENTRY_POINT_GROUP))
    legacy_get = getattr(discovered, "get", None)
    return list(legacy_get(ENTRY_POINT_GROUP, [])) if legacy_get is not None else []


def _coerce_plugin(target: Any, label: str) -> Plugin:
    """Turn a class, instance or setup function into a ``Plugin``."""
    if isinstance(target, Plugin):
        return target
    if isinstance(target, type):
        if issubclass(target, Plugin):
            return target()
        raise PluginLoadError(f"Plugin class {label!r} must subclass Plugin")
    if callable(target):
        return FunctionPlugin(name=label, setup=target)
    raise PluginLoadError(f"Plugin target {label!r} did not produce a Plugin or setup function")


def _load_target(label: str) -> Plugin:
    """Import and coerce one dotted path or entry-point object."""
    if not isinstance(label, str):
        # Already an EntryPoint object.
        loaded = label.load()
        return _coerce_plugin(loaded, getattr(label, "name", repr(label)))
    try:
        imported = import_string(label)
    except (ImportError, AttributeError) as exc:
        raise PluginLoadError(f"Could not import plugin {label!r}: {exc}") from exc
    return _coerce_plugin(imported, label)


def _dependency_order(entries: dict[str, PluginEntry]) -> list[str]:
    """Topologically order enabled plugins so dependencies set up first."""
    order: list[str] = []
    done: set[str] = set()
    visiting: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        if name in done:
            return
        if name in visiting:
            cycle = " -> ".join((*path, name))
            raise PluginDependencyError(f"Plugin dependency cycle: {cycle}")
        entry = entries[name]
        visiting.add(name)
        for dependency in entry.plugin.requires:
            if dependency not in entries:
                raise PluginDependencyError(
                    f"Plugin {name!r} requires missing plugin {dependency!r}"
                )
            if not entries[dependency].enabled:
                raise PluginDependencyError(
                    f"Plugin {name!r} requires disabled plugin {dependency!r}"
                )
            visit(dependency, (*path, name))
        visiting.discard(name)
        done.add(name)
        order.append(name)

    for name in entries:
        visit(name, ())
    return order


def load_plugins(
    *,
    targets: Sequence[str] | None = None,
    registry: HookRegistry | None = None,
) -> tuple[PluginEntry, ...]:
    """Discover, validate and set up plugins.

    ``targets`` bypasses settings discovery for tests. Plugins already loaded by
    name are skipped, so calling this again is safe.
    """
    target_registry = registry if registry is not None else hook_registry
    disabled = set(getattr(settings, "DJANKI_PLUGIN_DISABLED", []))
    strict = bool(getattr(settings, "DJANKI_PLUGIN_STRICT", True))

    pending: list[tuple[str, str]] = []
    if targets is not None:
        pending.extend(("explicit", target) for target in targets)
    else:
        pending.extend(_configured_targets())

    for source, label in pending:
        try:
            plugin = _load_target(label)
        except PluginError:
            if strict:
                raise
            logger.exception("Skipping plugin %r from %s", label, source)
            continue
        if plugin.name in _LOADED:
            continue
        entry = register_plugin(plugin, source=source)
        entry.enabled = plugin.name not in disabled

    entries = {entry.name: entry for entry in registered_plugins() if entry.enabled}
    if not entries:
        return registered_plugins()

    try:
        order = _dependency_order(entries)
    except PluginDependencyError:
        if strict:
            raise
        logger.exception("Plugin dependency validation failed")
        return registered_plugins()

    for name in order:
        entry = entries[name]
        if entry.setup:
            continue
        api = PluginAPI(entry.plugin, target_registry)
        try:
            entry.plugin.setup(api)
        except Exception as exc:
            entry.error = str(exc)
            for spec, implementation_name in api.registered:
                target_registry.unregister(spec, implementation_name)
            if strict:
                raise PluginLoadError(f"Plugin {name!r} failed during setup: {exc}") from exc
            logger.exception("Plugin %s failed during setup and was disabled", name)
            entry.enabled = False
            continue
        entry.implementations.extend(api.registered)
        entry.setup = True
    return registered_plugins()


def import_module_plugin(module_name: str) -> Plugin:
    """Import ``module_name`` and read its ``PLUGIN`` manifest.

    Convenience for ``DJANKI_PLUGINS`` users who prefer a module-level manifest
    over a dotted class path.
    """
    module = importlib.import_module(module_name)
    plugin = getattr(module, "PLUGIN", None)
    if plugin is None:
        raise PluginLoadError(f"Module {module_name!r} has no PLUGIN manifest")
    return _coerce_plugin(plugin, module_name)


def plugin_summary() -> list[dict[str, Any]]:
    """Return a JSON-friendly summary for the management command and diagnostics."""
    return [
        {
            "name": entry.name,
            "version": entry.version,
            "description": entry.plugin.description,
            "requires": list(entry.plugin.requires),
            "source": entry.source,
            "enabled": entry.enabled,
            "error": entry.error,
            "implementations": [
                {
                    "spec": spec,
                    "name": implementation_name,
                }
                for spec, implementation_name in entry.implementations
            ],
        }
        for entry in registered_plugins()
    ]


__all__ = [
    "ENTRY_POINT_GROUP",
    "FunctionPlugin",
    "HookImplMarker",
    "Plugin",
    "PluginAPI",
    "PluginCapabilityError",
    "PluginDependencyError",
    "PluginEntry",
    "PluginError",
    "PluginLoadError",
    "hookimpl",
    "import_module_plugin",
    "load_plugins",
    "plugin_summary",
    "register_plugin",
    "registered_plugins",
    "reset_plugins",
]
