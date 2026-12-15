"""Typed, ordered hook contracts shared by the domain and the plugin host.

This module is deliberately free of ``apps.*`` imports: it is the language-neutral
contract layer between core services, the web UI and plugins. Domain apps register
implementations; the plugin host loads them from Django apps or entry points.

Two kinds of hook exist:

``action``
    A side effect. Handlers receive keyword arguments named by the spec and return
    nothing. Failures propagate by default so a hook that runs inside a domain
    transaction can roll the transaction back.

``filter``
    A value transform. Handlers receive the current value positionally and keyword
    arguments from the spec, and return a replacement (or ``None`` to leave the
    value unchanged). Filters run in priority order, lowest priority first.

``first``
    Like a filter, but the first non-``None`` result wins and later handlers are
    skipped. Used for lookups where a plugin may answer a question.

The registry is process-local and populated at startup. It is intentionally not a
message queue or a database-backed event bus: hooks run synchronously in the
caller's transaction. Durable cross-process notification belongs to the
transactional outbox instead.
"""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

logger = logging.getLogger("djanki.hooks")


class HookKind(StrEnum):
    """The result semantics of a hook contract."""

    ACTION = "action"
    FILTER = "filter"
    FIRST = "first"


class ErrorPolicy(StrEnum):
    """What happens when one implementation raises."""

    PROPAGATE = "propagate"
    ISOLATE = "isolate"


class HookError(ValueError):
    """Base class for hook registry errors.

    Subclasses ``ValueError`` so callers that validated hook names long before the
    typed registry existed keep raising the same exception family.
    """


class HookRegistrationError(HookError):
    """A hook implementation or specification is invalid."""


class UnknownHookError(HookError):
    """A hook name was used that no application declared."""


class HookResultError(HookError):
    """A hook implementation returned a value that violates the declared type."""


class HookVeto(Exception):
    """Raised by a before-action listener to abort the operation.

    ``emit`` deliberately does not catch it, so a veto raised inside a service's
    ``transaction.atomic()`` rolls the write back. Services that surface the
    operation to a user should catch it and translate it into their own domain
    error; the hook registry itself has no opinion about HTTP status codes.
    """


@dataclass(frozen=True, slots=True)
class HookDiagnostic:
    """One contract problem found while registering or validating hooks.

    Diagnostics are accumulated so ``manage.py plugins --check`` can report a
    registration that failed earlier in the process (for example during a
    non-strict plugin setup) instead of silently forgetting it.
    """

    code: str
    spec: str
    message: str


@dataclass(frozen=True, slots=True)
class HookSpec:
    """The declared contract for one hook point.

    ``parameters`` names the arguments every handler must accept. Filters receive
    the first parameter positionally and the rest by keyword; action and
    first-result handlers receive every parameter by keyword (``**kwargs`` accepts
    the ones not named explicitly). The names are documentation and a startup
    check against typos; ``parameter_docs`` supplies the human description shown
    by ``manage.py plugins --hooks``.

    ``return_type`` is enforced at runtime for filter and first-result hooks when
    a listener returns a non-``None`` value. It is deliberately a small runtime
    type check rather than static analysis: plugins are ordinary Python objects
    and may be decorated or monkey-patched.
    """

    name: str
    kind: HookKind
    description: str
    parameters: tuple[str, ...] = ()
    error_policy: ErrorPolicy = ErrorPolicy.PROPAGATE
    since: str = "1"
    parameter_docs: Mapping[str, str] = field(default_factory=dict)
    return_type: type | tuple[type, ...] | None = None
    return_description: str = ""
    requires_provider: bool = False

    @property
    def return_type_name(self) -> str:
        """Return a stable human-readable name for the documented return type."""
        if self.return_type is None:
            return "None"
        if isinstance(self.return_type, tuple):
            return " | ".join(item.__name__ for item in self.return_type)
        return self.return_type.__name__


@dataclass(frozen=True, slots=True)
class HookImplementation:
    """One registered handler for one hook point."""

    spec: str
    name: str
    plugin: str
    callback: Callable[..., object]
    priority: int = 0
    sequence: int = 0
    metadata: Mapping[str, object] = field(default_factory=dict)
    declared_kind: HookKind | None = None

    @property
    def sort_key(self) -> tuple[int, int]:
        """Return the execution key; equal priorities keep registration order."""
        return (self.priority, self.sequence)


# Built-in contracts. Applications may add their own specs at import time; the
# built-in set covers domain lifecycle events and the cross-cutting filters used by
# the web UI and search.
_OPERATION_PARAMETERS = (
    "event",
    "target_type",
    "target_id",
    "actor",
    "target_title",
    "reason",
    "details",
)

BUILTIN_SPECS: tuple[HookSpec, ...] = (
    HookSpec(
        name="operation",
        kind=HookKind.ACTION,
        description="One normalized operation-log event; every lifecycle event also emits this.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.created",
        kind=HookKind.ACTION,
        description="A page and its first revision were created.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.edited",
        kind=HookKind.ACTION,
        description="A new revision became the page's current revision.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.moved",
        kind=HookKind.ACTION,
        description="A page title was renamed.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.merge_history",
        kind=HookKind.ACTION,
        description="A source page's older revisions were merged into another page.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.deleted",
        kind=HookKind.ACTION,
        description="A page was soft-deleted.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.restored",
        kind=HookKind.ACTION,
        description="A soft-deleted page was restored.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.protected",
        kind=HookKind.ACTION,
        description="A page protection level changed.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="revision.suppressed",
        kind=HookKind.ACTION,
        description="A revision was suppressed from public view.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="revision.unsuppressed",
        kind=HookKind.ACTION,
        description="A suppressed revision was made visible again.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="page.patrolled",
        kind=HookKind.ACTION,
        description="A revision was marked patrolled.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="user.blocked",
        kind=HookKind.ACTION,
        description="A user, IP address or range was blocked.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="user.unblocked",
        kind=HookKind.ACTION,
        description="A block was lifted.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="user.rights_changed",
        kind=HookKind.ACTION,
        description="A user's group membership changed.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="user.renamed",
        kind=HookKind.ACTION,
        description="A user account was renamed.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="file.uploaded",
        kind=HookKind.ACTION,
        description="A file revision was uploaded.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="file.moved",
        kind=HookKind.ACTION,
        description="A file was renamed.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="file.deleted",
        kind=HookKind.ACTION,
        description="A file and its description page were soft-deleted.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="file.restored",
        kind=HookKind.ACTION,
        description="A soft-deleted file and its description page were restored.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="interface.message_saved",
        kind=HookKind.ACTION,
        description="An interface message override was projected from a page revision.",
        parameters=_OPERATION_PARAMETERS,
    ),
    HookSpec(
        name="interface.text",
        kind=HookKind.FILTER,
        description="Transform resolved interface text before it is rendered.",
        parameters=("value", "key", "language", "params"),
        parameter_docs={
            "value": "Resolved and interpolated interface text.",
            "key": "Interface message key.",
            "language": "Normalized language code.",
            "params": "Interpolation parameters mapping.",
        },
        return_type=str,
        return_description="Replacement text, or None to leave it unchanged.",
    ),
    HookSpec(
        name="render.html",
        kind=HookKind.FILTER,
        description="Transform rendered page HTML before it is placed in the document.",
        parameters=("value", "page", "content_model"),
        parameter_docs={
            "value": "Rendered HTML fragment.",
            "page": "Page object being rendered.",
            "content_model": "Content model of the main slot.",
        },
        return_type=str,
        return_description="Replacement HTML, or None to leave it unchanged.",
    ),
    HookSpec(
        name="search.query",
        kind=HookKind.FILTER,
        description="Transform a user's search query before the backend runs it.",
        parameters=("value", "user"),
        parameter_docs={
            "value": "Normalized query string.",
            "user": "The requesting user object, or an anonymous user.",
        },
        return_type=str,
        return_description="Replacement query string, or None to leave it unchanged.",
    ),
    # --- Typed service-boundary contracts (hooks v1.1) ---------------------
    # The lifecycle actions above fire *after* a change. The contracts below fire
    # *before* the mutation (so a listener can transform or veto) or expose a
    # specific payload that the generic operation envelope cannot express.
    HookSpec(
        name="revision.before_create",
        kind=HookKind.FILTER,
        description="Transform or veto a revision draft before it is written.",
        parameters=("value", "page_id", "actor", "base_revid", "content_model"),
        parameter_docs={
            "value": (
                "Mutable draft mapping with ``main`` (canonical text), "
                "``properties`` (dict), ``comment`` (str) and "
                "``content_model`` (str or None)."
            ),
            "page_id": "Primary key of the page receiving the revision.",
            "actor": "The user or IP performing the edit.",
            "base_revid": "Revision the edit was based on, or None for creation.",
            "content_model": "Content model of the main slot.",
        },
        return_type=dict,
        return_description=(
            "Replacement draft mapping, or None to leave it unchanged. Raise "
            "HookVeto (or a domain error) to abort the write."
        ),
        since="1.1",
    ),
    HookSpec(
        name="revision.after_create",
        kind=HookKind.ACTION,
        description="A revision and its slots were written and projected.",
        parameters=(
            "page_id",
            "revision_id",
            "revision_number",
            "actor",
            "summary",
            "content_model",
            "slots",
        ),
        parameter_docs={
            "page_id": "Page that received the revision.",
            "revision_id": "Global revision id (MediaWiki revid).",
            "revision_number": "Per-page revision number.",
            "actor": "Author user or IP.",
            "summary": "Edit summary/comment.",
            "content_model": "Content model of the main slot.",
            "slots": "Mapping of slot role to canonical text.",
        },
        return_description="None; the revision is already durable.",
        since="1.1",
    ),
    HookSpec(
        name="page.delete",
        kind=HookKind.ACTION,
        description="Runs before a page is soft-deleted; raise HookVeto to abort.",
        parameters=("page_id", "actor", "reason", "base_revid", "revision_id"),
        parameter_docs={
            "page_id": "Page about to be deleted.",
            "actor": "Performer.",
            "reason": "Deletion reason.",
            "base_revid": "Revision the caller believes is current.",
            "revision_id": "Current revision being withdrawn.",
        },
        return_description="None. Raise HookVeto to abort the deletion.",
        since="1.1",
    ),
    HookSpec(
        name="page.restore",
        kind=HookKind.ACTION,
        description="Runs before a soft-deleted page is restored; raise HookVeto to abort.",
        parameters=("page_id", "actor", "reason", "base_revid", "revision_id"),
        parameter_docs={
            "page_id": "Page about to be restored.",
            "actor": "Performer.",
            "reason": "Restore reason.",
            "base_revid": "Revision the caller believes is current.",
            "revision_id": "Revision that will become current again.",
        },
        return_description="None. Raise HookVeto to abort the restore.",
        since="1.1",
    ),
    HookSpec(
        name="block.create",
        kind=HookKind.ACTION,
        description="Runs before a user, IP or range block is created; raise to abort.",
        parameters=("actor", "target", "target_type", "reason", "expires_at", "autoblock"),
        parameter_docs={
            "actor": "Blocking user.",
            "target": "User object or IP/range string being blocked.",
            "target_type": "One of ``user``, ``ip`` or ``ip_range``.",
            "reason": "Block reason.",
            "expires_at": "Timezone-aware expiry, or None for indefinite.",
            "autoblock": "Whether this is an automatic block.",
        },
        return_description="None. Raise HookVeto to abort the block.",
        since="1.1",
    ),
    HookSpec(
        name="block.lift",
        kind=HookKind.ACTION,
        description="Runs before a block is lifted; raise HookVeto to abort.",
        parameters=("actor", "target", "target_type", "reason"),
        parameter_docs={
            "actor": "User lifting the block.",
            "target": "User object or IP/range string.",
            "target_type": "One of ``user``, ``ip`` or ``ip_range``.",
            "reason": "Unblock reason.",
        },
        return_description="None. Raise HookVeto to abort the lift.",
        since="1.1",
    ),
    HookSpec(
        name="protection.change",
        kind=HookKind.ACTION,
        description="Runs before a page protection level changes; raise to abort.",
        parameters=("page_id", "actor", "action", "level", "expires_at", "cascade", "reason"),
        parameter_docs={
            "page_id": "Protected page.",
            "actor": "Performer.",
            "action": "Protected action, e.g. ``edit`` or ``move``.",
            "level": "New protection level, or None to unprotect.",
            "expires_at": "Timezone-aware expiry, or None for indefinite.",
            "cascade": "Whether the protection cascades.",
            "reason": "Protection log reason.",
        },
        return_description="None. Raise HookVeto to abort the change.",
        since="1.1",
    ),
    HookSpec(
        name="tag.apply",
        kind=HookKind.ACTION,
        description="Change tags were applied to a revision.",
        parameters=("revision_id", "tags", "actor", "reason"),
        parameter_docs={
            "revision_id": "Tagged revision.",
            "tags": "Sequence of applied tag names.",
            "actor": "Performer.",
            "reason": "Optional reason.",
        },
        return_description="None; tags are already durable.",
        since="1.1",
    ),
    HookSpec(
        name="tag.remove",
        kind=HookKind.ACTION,
        description="Change tags were removed from a revision.",
        parameters=("revision_id", "tags", "actor", "reason"),
        parameter_docs={
            "revision_id": "Revision whose tags changed.",
            "tags": "Sequence of removed tag names.",
            "actor": "Performer.",
            "reason": "Optional reason.",
        },
        return_description="None; tags are already durable.",
        since="1.1",
    ),
    HookSpec(
        name="email.send",
        kind=HookKind.FILTER,
        description="Transform an outbound email envelope before delivery; raise to veto.",
        parameters=("value", "actor", "kind"),
        parameter_docs={
            "value": (
                "Envelope mapping with ``to`` (list of addresses), ``subject``, "
                "``body``, ``from_email``, ``reply_to`` and ``headers``."
            ),
            "actor": "User credited with triggering the message, or None.",
            "kind": "Message kind, e.g. ``confirmation``, ``password_reset``, ``user``.",
        },
        return_type=dict,
        return_description=(
            "Replacement envelope mapping, or None to leave it unchanged. Raise "
            "HookVeto to block delivery."
        ),
        since="1.1",
    ),
    HookSpec(
        name="rollback.perform",
        kind=HookKind.ACTION,
        description="A rollback created a restoring revision.",
        parameters=(
            "page_id",
            "actor",
            "target_user",
            "revision_id",
            "reverted_revision_ids",
            "summary",
        ),
        parameter_docs={
            "page_id": "Rolled-back page.",
            "actor": "Performer.",
            "target_user": "User whose revisions were reverted.",
            "revision_id": "New revision that restored the earlier state.",
            "reverted_revision_ids": "Revisions or page revision numbers reverted.",
            "summary": "Rollback summary.",
        },
        return_description="None; the restoring revision is already durable.",
        since="1.1",
    ),
    HookSpec(
        name="parser.before_parse",
        kind=HookKind.FILTER,
        description="Transform source text before the parser expands or parses it.",
        parameters=("value", "content_model", "page", "context_title", "user"),
        parameter_docs={
            "value": "Source text (canonical wikitext or Markdown).",
            "content_model": "Content model of the source slot.",
            "page": "Page object, or None for previews and API parses.",
            "context_title": "Full title used for page-dependent expansion.",
            "user": "Requesting user, or an anonymous user.",
        },
        return_type=str,
        return_description="Replacement source text, or None to leave it unchanged.",
        since="1.1",
    ),
    HookSpec(
        name="renderer.before_render",
        kind=HookKind.FILTER,
        description="Transform expanded source immediately before HTML rendering.",
        parameters=("value", "content_model", "page", "context_title", "user"),
        parameter_docs={
            "value": "Expanded source text handed to the renderer.",
            "content_model": "Content model of the source slot.",
            "page": "Page object, or None for previews and API parses.",
            "context_title": "Full title used for page-dependent rendering.",
            "user": "Requesting user, or an anonymous user.",
        },
        return_type=str,
        return_description="Replacement source text, or None to leave it unchanged.",
        since="1.1",
    ),
    HookSpec(
        name="extension.lookup",
        kind=HookKind.FIRST,
        description="Answer an extension lookup; the first non-None result wins.",
        parameters=("key", "context"),
        parameter_docs={
            "key": "Lookup key chosen by the feature asking the question.",
            "context": "Mapping of feature-specific context values.",
        },
        return_type=None,
        return_description="The first non-None value supplied by a listener.",
        since="1.1",
    ),
)


class HookRegistry:
    """A thread-safe registry of hook specifications and implementations."""

    def __init__(self) -> None:
        """Create an empty registry with no specs or implementations."""
        self._lock = threading.RLock()
        self._specs: dict[str, HookSpec] = {}
        self._implementations: dict[str, dict[str, HookImplementation]] = {}
        self._diagnostics: list[HookDiagnostic] = []
        self._sequence = 0

    def add_spec(self, spec: HookSpec) -> None:
        """Declare a hook contract. Re-declaring the same name replaces it."""
        if not spec.name.strip():
            raise HookRegistrationError("A hook spec needs a non-empty name")
        with self._lock:
            self._specs[spec.name] = spec

    def add_specs(self, specs: Iterable[HookSpec]) -> None:
        """Declare several hook contracts at once."""
        for spec in specs:
            self.add_spec(spec)

    def remove_spec(self, name: str) -> bool:
        """Remove a declared contract and its implementations, returning whether it existed."""
        with self._lock:
            existed = self._specs.pop(name, None) is not None
            self._implementations.pop(name, None)
            return existed

    def diagnostics(self) -> tuple[HookDiagnostic, ...]:
        """Return accumulated registration and validation problems."""
        with self._lock:
            return tuple(self._diagnostics)

    def clear_diagnostics(self) -> None:
        """Forget accumulated diagnostics. Intended for tests and long-lived workers."""
        with self._lock:
            self._diagnostics.clear()

    def validate(self) -> tuple[HookDiagnostic, ...]:
        """Return diagnostics for the current registry state.

        This combines problems recorded while registrations were attempted with
        checks that can only be made once every plugin has set up, such as a
        contract that declares ``requires_provider`` and has no listener.
        """
        with self._lock:
            diagnostics = list(self._diagnostics)
            for spec in self._specs.values():
                if spec.requires_provider and not self._implementations.get(spec.name):
                    diagnostics.append(
                        HookDiagnostic(
                            code="missing_provider",
                            spec=spec.name,
                            message=(
                                f"Hook spec {spec.name!r} requires at least one provider "
                                "but no listener is registered"
                            ),
                        )
                    )
            return tuple(diagnostics)

    def _record_diagnostic(self, code: str, spec: str, message: str) -> None:
        """Append one diagnostic while holding the registry lock."""
        with self._lock:
            self._record_diagnostic_locked(code, spec, message)

    def _record_diagnostic_locked(self, code: str, spec: str, message: str) -> None:
        """Append one diagnostic; the caller already holds ``self._lock``."""
        self._diagnostics.append(HookDiagnostic(code=code, spec=spec, message=message))

    def get_spec(self, name: str) -> HookSpec:
        """Return a declared spec, raising ``UnknownHookError`` if absent."""
        try:
            return self._specs[name]
        except KeyError as exc:
            raise UnknownHookError(f"Unknown hook: {name}") from exc

    def spec_names(self) -> tuple[str, ...]:
        """Return every declared hook name, sorted."""
        with self._lock:
            return tuple(sorted(self._specs))

    def register(
        self,
        spec_name: str,
        name: str,
        callback: Callable[..., object],
        *,
        plugin: str = "app",
        priority: int = 0,
        metadata: Mapping[str, object] | None = None,
        kind: HookKind | str | None = None,
    ) -> HookImplementation:
        """Register or replace one named implementation.

        Replacing a name keeps its position among equal-priority implementations,
        which makes idempotent ``AppConfig.ready()`` registrations deterministic.
        Replacing the name with a different callback, plugin or priority is
        recorded as a duplicate diagnostic so ``plugins --check`` can report it.

        ``kind`` optionally declares the listener's expected semantics. A
        declaration that disagrees with the spec is rejected.
        """
        try:
            spec = self.get_spec(spec_name)
        except UnknownHookError as exc:
            self._record_diagnostic("unknown_spec", spec_name, str(exc))
            raise
        if not name.strip():
            raise HookRegistrationError("A hook implementation needs a non-empty name")
        if not callable(callback):
            raise HookRegistrationError("Hook implementations must be callable")

        declared_kind = _coerce_kind(kind)
        if declared_kind is not None and declared_kind is not spec.kind:
            message = (
                f"Hook {spec_name} implementation {name!r} declares kind "
                f"{declared_kind.value!r} but the contract is {spec.kind.value!r}"
            )
            self._record_diagnostic("kind_mismatch", spec_name, message)
            raise HookRegistrationError(message)

        try:
            self._validate_signature(spec, callback)
        except HookRegistrationError as exc:
            self._record_diagnostic("signature", spec_name, str(exc))
            raise

        with self._lock:
            self._sequence += 1
            existing = self._implementations.get(spec_name, {}).get(name)
            if existing is not None and not _same_registration(
                existing,
                callback=callback,
                plugin=plugin,
                priority=priority,
                declared_kind=declared_kind,
            ):
                self._record_diagnostic_locked(
                    "duplicate",
                    spec_name,
                    (
                        f"Duplicate hook implementation {spec_name!r}/{name!r} from "
                        f"plugin {existing.plugin!r} replaced by {plugin!r}"
                    ),
                )
            implementation = HookImplementation(
                spec=spec_name,
                name=name,
                plugin=plugin,
                callback=callback,
                priority=priority,
                # Replacing a name keeps its original slot among equal priorities,
                # so re-running ready() does not reorder the pipeline.
                sequence=existing.sequence if existing is not None else self._sequence,
                metadata=dict(metadata or {}),
                declared_kind=declared_kind,
            )
            self._implementations.setdefault(spec_name, {})[name] = implementation
        return implementation

    def unregister(self, spec_name: str, name: str) -> bool:
        """Remove one implementation, returning whether it existed."""
        with self._lock:
            implementations = self._implementations.get(spec_name)
            if not implementations or name not in implementations:
                return False
            del implementations[name]
            if not implementations:
                del self._implementations[spec_name]
            return True

    def implementations(self, spec_name: str | None = None) -> tuple[HookImplementation, ...]:
        """Return implementations in execution order, optionally for one spec."""
        with self._lock:
            if spec_name is not None:
                self.get_spec(spec_name)
                entries = list(self._implementations.get(spec_name, {}).values())
            else:
                entries = [
                    implementation
                    for implementations in self._implementations.values()
                    for implementation in implementations.values()
                ]
        return tuple(sorted(entries, key=lambda implementation: implementation.sort_key))

    def emit(self, spec_name: str, **context: Any) -> None:
        """Run an action hook in priority order.

        The default ``propagate`` policy lets the caller's exception escape, which is
        what keeps a transaction consistent. ``isolate`` logs and continues so one
        misbehaving observer cannot fail a write.
        """
        spec = self.get_spec(spec_name)
        if spec.kind is not HookKind.ACTION:
            raise HookRegistrationError(f"{spec_name} is not an action hook")
        for implementation in self.implementations(spec_name):
            try:
                implementation.callback(**context)
            except Exception:
                if spec.error_policy is ErrorPolicy.ISOLATE:
                    logger.exception(
                        "Hook %s implementation %s failed (isolated)",
                        spec_name,
                        implementation.name,
                    )
                    continue
                raise

    def apply_filters(self, spec_name: str, value: Any, **context: Any) -> Any:
        """Run a filter hook and return the final value.

        Each listener returns a replacement or ``None``. A non-``None`` result is
        checked against ``spec.return_type``; a violation raises
        :class:`HookResultError` under the propagate policy, or is logged and
        skipped under ``isolate``.
        """
        spec = self.get_spec(spec_name)
        if spec.kind is not HookKind.FILTER:
            raise HookRegistrationError(f"{spec_name} is not a filter hook")
        current = value
        for implementation in self.implementations(spec_name):
            try:
                result = implementation.callback(current, **context)
            except Exception:
                if spec.error_policy is ErrorPolicy.ISOLATE:
                    logger.exception(
                        "Filter %s implementation %s failed (isolated)",
                        spec_name,
                        implementation.name,
                    )
                    continue
                raise
            if result is not None:
                if not self._matches_return_type(spec, result):
                    message = _result_type_message(spec, implementation, result)
                    if spec.error_policy is ErrorPolicy.ISOLATE:
                        logger.error("%s (isolated)", message)
                        continue
                    raise HookResultError(message)
                current = result
        return current

    def first_result(self, spec_name: str, **context: Any) -> Any:
        """Return the first non-``None`` result from a ``first`` hook.

        The first non-``None`` answer short-circuits the pipeline. Its type is
        checked against ``spec.return_type`` when one is documented.
        """
        spec = self.get_spec(spec_name)
        if spec.kind is not HookKind.FIRST:
            raise HookRegistrationError(f"{spec_name} is not a first-result hook")
        for implementation in self.implementations(spec_name):
            try:
                result = implementation.callback(**context)
            except Exception:
                if spec.error_policy is ErrorPolicy.ISOLATE:
                    logger.exception(
                        "Hook %s implementation %s failed (isolated)",
                        spec_name,
                        implementation.name,
                    )
                    continue
                raise
            if result is not None:
                if not self._matches_return_type(spec, result):
                    message = _result_type_message(spec, implementation, result)
                    if spec.error_policy is ErrorPolicy.ISOLATE:
                        logger.error("%s (isolated)", message)
                        continue
                    raise HookResultError(message)
                return result
        return None

    @staticmethod
    def _matches_return_type(spec: HookSpec, result: object) -> bool:
        """Return whether ``result`` satisfies the spec's documented return type."""
        if spec.return_type is None:
            return True
        try:
            return isinstance(result, spec.return_type)
        except TypeError:  # pragma: no cover - defensive for exotic annotations
            return True

    def clear(self) -> None:
        """Remove all implementations, specs and diagnostics. Intended for tests."""
        with self._lock:
            self._specs.clear()
            self._implementations.clear()
            self._diagnostics.clear()
            self._sequence = 0

    def _validate_signature(self, spec: HookSpec, callback: Callable[..., object]) -> None:
        """Fail early when a handler cannot accept the spec's arguments.

        Actions and first-result hooks are called with keyword arguments only, so
        every contract parameter must be passable by keyword. Filters receive the
        current value as their first positional argument, so that parameter must be
        positional-capable while every remaining contract parameter must be
        keyword-capable.
        """
        try:
            signature = inspect.signature(callback)
        except (TypeError, ValueError):
            return
        parameters = signature.parameters
        has_var_keyword = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
        )
        has_var_positional = any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters.values()
        )
        positional = {
            name
            for name, parameter in parameters.items()
            if parameter.kind
            in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        }
        keyword_capable = {
            name
            for name, parameter in parameters.items()
            if parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        positional_only = {
            name
            for name, parameter in parameters.items()
            if parameter.kind is inspect.Parameter.POSITIONAL_ONLY
        }

        if spec.kind is HookKind.FILTER and spec.parameters:
            first = spec.parameters[0]
            if not has_var_positional and first not in positional:
                raise HookRegistrationError(
                    f"{spec.kind.value.title()} hook {spec.name} implementation "
                    f"{callback!r} must accept {first!r} as its first positional parameter"
                )
            keyword_parameters = set(spec.parameters[1:])
        elif spec.kind is HookKind.FIRST:
            # First-result hooks are called with keyword arguments only.
            keyword_parameters = set(spec.parameters)
        else:
            keyword_parameters = set()

        if keyword_parameters:
            # A positional-only parameter cannot receive a keyword argument even when
            # ``**kwargs`` exists: CPython binds the keyword into ``**kwargs`` and
            # leaves the positional-only slot unbound, so the call raises TypeError.
            shadowed = keyword_parameters & positional_only
            if shadowed:
                raise HookRegistrationError(
                    f"Hook {spec.name} implementation {callback!r} declares "
                    f"parameter(s) positional-only but they are passed by keyword: "
                    f"{', '.join(sorted(shadowed))}"
                )
            if not has_var_keyword:
                missing = keyword_parameters - keyword_capable
                if missing:
                    raise HookRegistrationError(
                        f"Hook {spec.name} implementation {callback!r} does not accept "
                        f"required parameter(s): {', '.join(sorted(missing))}"
                    )

        if spec.kind is HookKind.ACTION and not has_var_keyword:
            positional_only_required = [
                name
                for name, parameter in parameters.items()
                if parameter.kind is inspect.Parameter.POSITIONAL_ONLY
                and parameter.default is inspect.Parameter.empty
            ]
            if positional_only_required:
                raise HookRegistrationError(
                    f"Action hook {spec.name} implementation {callback!r} requires "
                    "positional-only parameter(s) but actions are called with keywords: "
                    f"{', '.join(sorted(positional_only_required))}"
                )

        if not has_var_keyword:
            missing = set(spec.parameters) - keyword_capable
            if spec.kind is HookKind.FILTER and spec.parameters:
                # Filters pass the first parameter positionally; checked above.
                missing.discard(spec.parameters[0])
            if missing:
                raise HookRegistrationError(
                    f"Hook {spec.name} implementation {callback!r} does not accept "
                    f"required parameter(s): {', '.join(sorted(missing))}"
                )

        # ``**kwargs`` accepts unknown keywords but does not satisfy a required
        # named parameter, so check extras in both cases.
        required = {
            name
            for name, parameter in parameters.items()
            if parameter.default is inspect.Parameter.empty
            and parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            )
        }
        extra = required - set(spec.parameters)
        if extra:
            raise HookRegistrationError(
                f"Hook {spec.name} implementation {callback!r} requires parameter(s) "
                f"the contract does not provide: {', '.join(sorted(extra))}"
            )


def _coerce_kind(value: HookKind | str | None) -> HookKind | None:
    """Normalize an optional declared kind, rejecting unknown strings."""
    if value is None:
        return None
    if isinstance(value, HookKind):
        return value
    try:
        return HookKind(value)
    except ValueError as exc:
        raise HookRegistrationError(
            f"Unknown hook kind {value!r}; expected one of "
            f"{', '.join(kind.value for kind in HookKind)}"
        ) from exc


def _same_registration(
    existing: HookImplementation,
    *,
    callback: Callable[..., object],
    plugin: str,
    priority: int,
    declared_kind: HookKind | None,
) -> bool:
    """Return whether a repeat registration is the idempotent kind.

    ``AppConfig.ready()`` may run more than once in test settings. Re-registering
    the same callable under the same identity is expected; registering a different
    callable, plugin or priority is a duplicate worth reporting. Callables are
    compared with ``==`` so a freshly created bound method for the same instance
    and function still counts as the same registration.
    """
    return (
        existing.callback == callback
        and existing.plugin == plugin
        and existing.priority == priority
        and existing.declared_kind is declared_kind
    )


def _result_type_message(
    spec: HookSpec,
    implementation: HookImplementation,
    result: object,
) -> str:
    """Build the clear error shown when a listener violates its return contract."""
    return (
        f"{spec.kind.value.title()} hook {spec.name} implementation "
        f"{implementation.name!r} returned {type(result).__name__}; "
        f"the contract requires {spec.return_type_name}"
    )


hook_registry = HookRegistry()
"""The process-wide hook registry."""

hook_registry.add_specs(BUILTIN_SPECS)


def apply_filters(spec_name: str, value: Any, **context: Any) -> Any:
    """Convenience wrapper around :meth:`HookRegistry.apply_filters`."""
    return hook_registry.apply_filters(spec_name, value, **context)


def emit(spec_name: str, **context: Any) -> None:
    """Convenience wrapper around :meth:`HookRegistry.emit`."""
    hook_registry.emit(spec_name, **context)


def first_result(spec_name: str, **context: Any) -> Any:
    """Convenience wrapper around :meth:`HookRegistry.first_result`."""
    return hook_registry.first_result(spec_name, **context)


__all__ = [
    "BUILTIN_SPECS",
    "ErrorPolicy",
    "HookDiagnostic",
    "HookError",
    "HookImplementation",
    "HookKind",
    "HookRegistrationError",
    "HookRegistry",
    "HookResultError",
    "HookSpec",
    "HookVeto",
    "UnknownHookError",
    "apply_filters",
    "emit",
    "first_result",
    "hook_registry",
]
