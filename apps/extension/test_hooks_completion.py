"""Completion tests for typed hooks, validation and the reference plugin.

Phase E1 extends the contract layer only: these tests exercise the registry, the
``plugins`` command and the emission helpers without wiring the domain services.
"""

from __future__ import annotations

import json
from io import StringIO
from typing import cast

import pytest
from django.core.management import CommandError, call_command

from apps.core.services import hooks_helpers
from apps.extension.plugins import (
    Plugin,
    hookimpl,
    load_plugins,
    register_plugin,
    registered_plugins,
    reset_plugins,
)
from common.hooks import (
    ErrorPolicy,
    HookKind,
    HookRegistry,
    HookRegistrationError,
    HookResultError,
    HookSpec,
    HookVeto,
    UnknownHookError,
    first_result,
    hook_registry,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolate_hook_registry():
    """Restore the process-wide registry after every test in this module."""
    reset_plugins()
    hook_registry.clear_diagnostics()
    specs_before = set(hook_registry.spec_names())
    implementations_before = {
        (implementation.spec, implementation.name)
        for implementation in hook_registry.implementations()
    }
    yield
    reset_plugins()
    for implementation in list(hook_registry.implementations()):
        if (implementation.spec, implementation.name) not in implementations_before:
            hook_registry.unregister(implementation.spec, implementation.name)
    for name in set(hook_registry.spec_names()) - specs_before:
        hook_registry.remove_spec(name)
    hook_registry.clear_diagnostics()


def _load(plugin: Plugin) -> None:
    """Register an already constructed plugin and run its setup."""
    register_plugin(plugin, source="test")
    load_plugins(targets=[])


def _registered_plugin(name: str) -> Plugin:
    """Return the constructed plugin instance registered under ``name``."""
    for entry in registered_plugins():
        if entry.name == name:
            return entry.plugin
    raise AssertionError(f"plugin {name!r} is not loaded")


class ReferencePlugin(Plugin):
    """Reference listeners covering action, filter and first-result contracts."""

    name = "reference.hooks"
    version = "1.0.0"
    description = "Reference listeners for the typed hook contracts."

    def __init__(self) -> None:
        """Initialize the observable call log."""
        self.calls: list[str] = []
        self.events: list[dict[str, object]] = []

    def setup(self, api) -> None:
        """Register one listener per contract kind."""
        api.register(
            "revision.before_create",
            self.add_review_note,
            name="reference.comment",
            priority=10,
            kind=HookKind.FILTER,
        )
        api.register(
            "revision.after_create",
            self.record_early,
            name="reference.after_early",
            priority=5,
            kind=HookKind.ACTION,
        )
        api.register(
            "revision.after_create",
            self.record_late,
            name="reference.after_late",
            priority=20,
            kind=HookKind.ACTION,
        )
        api.register(
            "extension.lookup",
            self.answer,
            name="reference.answer",
            priority=10,
            kind=HookKind.FIRST,
        )
        api.register(
            "email.send",
            self.decorate_subject,
            name="reference.email",
            priority=5,
            kind=HookKind.FILTER,
        )

    def add_review_note(self, value, **_):
        """Append a review marker to the draft comment."""
        self.calls.append("before_create")
        value["comment"] = f"{value['comment']} [reviewed]".strip()
        return value

    def record_early(self, **context):
        """Record the action event first."""
        self.calls.append("after_early")
        self.events.append(context)

    def record_late(self, **context):
        """Record the action event last."""
        self.calls.append("after_late")

    def answer(self, key, **_):
        """Answer a well-known lookup key."""
        self.calls.append(f"lookup:{key}")
        return 42 if key == "answer" else None

    def decorate_subject(self, value, **_):
        """Prefix an outbound subject."""
        value["subject"] = f"[djanki] {value['subject']}"
        return value


class EarlyFilterPlugin(Plugin):
    """A second filter plugin with a lower priority than the reference plugin."""

    name = "reference.early-filter"

    def setup(self, api) -> None:
        """Register the early draft listener."""
        api.register(
            "revision.before_create",
            self.suffix,
            name="early.suffix",
            priority=5,
            kind=HookKind.FILTER,
        )

    def suffix(self, value, **_):
        """Append an early marker."""
        value["comment"] = f"{value['comment']} [early]".strip()
        return value


class LateFirstPlugin(Plugin):
    """A first-result listener that must not run when an earlier one answers."""

    name = "reference.late-first"

    def __init__(self) -> None:
        """Initialize the call flag."""
        self.called = False

    def setup(self, api) -> None:
        """Register a late first-result listener."""
        api.register(
            "extension.lookup",
            self.answer,
            name="late.answer",
            priority=50,
            kind=HookKind.FIRST,
        )

    def answer(self, key, **_):
        """Mark that the late listener ran."""
        self.called = True
        return 99


class UnknownHookPlugin(Plugin):
    """Register an undeclared hook to prove setup isolation and --check."""

    name = "reference.unknown"

    def setup(self, api) -> None:
        """Attempt a typo'd hook name."""
        api.register("does.not.exist", lambda **_: None)


class DecoratedReferencePlugin(Plugin):
    """Use ``@hookimpl`` with an explicit kind."""

    name = "reference.decorated"

    @hookimpl("interface.text", priority=1, kind=HookKind.FILTER)
    def bracket(self, value, **_):
        """Wrap interface text in brackets."""
        return f"[{value}]"

    def setup(self, api) -> None:
        """Register the decorated method."""
        api.implementing(self)


def test_new_contracts_are_declared_with_kinds_arguments_and_returns():
    """Every phase E1 contract exists with its documented shape."""
    expected: dict[str, tuple[HookKind, tuple[str, ...], str | None]] = {
        "revision.before_create": (
            HookKind.FILTER,
            ("value", "page_id", "actor", "base_revid", "content_model"),
            "dict",
        ),
        "revision.after_create": (
            HookKind.ACTION,
            (
                "page_id",
                "revision_id",
                "revision_number",
                "actor",
                "summary",
                "content_model",
                "slots",
            ),
            "None",
        ),
        "page.delete": (
            HookKind.ACTION,
            ("page_id", "actor", "reason", "base_revid", "revision_id"),
            "None",
        ),
        "page.restore": (
            HookKind.ACTION,
            ("page_id", "actor", "reason", "base_revid", "revision_id"),
            "None",
        ),
        "block.create": (
            HookKind.ACTION,
            ("actor", "target", "target_type", "reason", "expires_at", "autoblock"),
            "None",
        ),
        "block.lift": (
            HookKind.ACTION,
            ("actor", "target", "target_type", "reason"),
            "None",
        ),
        "protection.change": (
            HookKind.ACTION,
            ("page_id", "actor", "action", "level", "expires_at", "cascade", "reason"),
            "None",
        ),
        "tag.apply": (
            HookKind.ACTION,
            ("revision_id", "tags", "actor", "reason"),
            "None",
        ),
        "tag.remove": (
            HookKind.ACTION,
            ("revision_id", "tags", "actor", "reason"),
            "None",
        ),
        "email.send": (
            HookKind.FILTER,
            ("value", "actor", "kind"),
            "dict",
        ),
        "rollback.perform": (
            HookKind.ACTION,
            (
                "page_id",
                "actor",
                "target_user",
                "revision_id",
                "reverted_revision_ids",
                "summary",
            ),
            "None",
        ),
        "parser.before_parse": (
            HookKind.FILTER,
            ("value", "content_model", "page", "context_title", "user"),
            "str",
        ),
        "renderer.before_render": (
            HookKind.FILTER,
            ("value", "content_model", "page", "context_title", "user"),
            "str",
        ),
        "extension.lookup": (
            HookKind.FIRST,
            ("key", "context"),
            "None",
        ),
    }
    for name, (kind, parameters, return_type) in expected.items():
        spec = hook_registry.get_spec(name)
        assert spec.kind is kind, name
        assert spec.parameters == parameters, name
        assert spec.return_type_name == return_type, name
        assert spec.return_description, name
        assert all(spec.parameter_docs.get(parameter) for parameter in spec.parameters), name


def test_hook_names_only_contains_action_contracts():
    """The legacy ``HOOK_NAMES`` set stays action-only and gains the new actions."""
    from apps.core.hooks import HOOK_NAMES

    assert {"revision.after_create", "page.delete", "block.create", "tag.apply"} <= HOOK_NAMES
    assert "revision.before_create" not in HOOK_NAMES
    assert "email.send" not in HOOK_NAMES
    assert "extension.lookup" not in HOOK_NAMES


def test_reference_plugin_end_to_end_orders_filters_and_actions():
    """The reference plugin transforms a draft and observes the write in order."""
    _load(ReferencePlugin())
    _load(EarlyFilterPlugin())
    plugin = cast(ReferencePlugin, _registered_plugin("reference.hooks"))

    draft = hooks_helpers.build_revision_draft(
        main="Body",
        properties={"titles": {"primary": "Sample"}},
        comment="note",
        content_model="markdown",
    )
    effective = hooks_helpers.apply_revision_before_create(
        draft, page_id=7, actor=None, base_revid=3
    )
    assert effective["comment"] == "note [early] [reviewed]"

    hooks_helpers.emit_revision_after_create(
        page_id=7,
        revision_id=100,
        revision_number=1,
        actor=None,
        summary="note",
        content_model="markdown",
        slots={"main": "Body"},
    )
    assert plugin.calls == ["before_create", "after_early", "after_late"]
    assert plugin.events[0]["revision_id"] == 100
    assert plugin.events[0]["slots"] == {"main": "Body"}

    envelope = hooks_helpers.filter_email_envelope(
        {
            "to": ["reader@example.com"],
            "subject": "Hello",
            "body": "Body",
            "from_email": None,
            "reply_to": None,
            "headers": {},
        },
        kind="notification",
    )
    assert envelope["subject"] == "[djanki] Hello"


def test_first_result_short_circuits_and_falls_through():
    """A first hook stops at the first non-None answer and otherwise continues."""
    _load(ReferencePlugin())
    _load(LateFirstPlugin())
    late = cast(LateFirstPlugin, _registered_plugin("reference.late-first"))

    assert first_result("extension.lookup", key="answer", context={}) == 42
    assert late.called is False

    assert first_result("extension.lookup", key="something-else", context={}) == 99
    assert late.called is True


def test_hookimpl_declares_a_matching_kind():
    """``@hookimpl`` forwards the declared kind through the plugin API."""
    _load(DecoratedReferencePlugin())
    assert hook_registry.apply_filters("interface.text", "x") == "[x]"


def test_before_action_listener_can_veto_by_raising():
    """A ``HookVeto`` escapes ``emit`` so the caller's transaction rolls back."""
    fired: list[str] = []

    def veto(**_) -> None:
        """Refuse the deletion."""
        raise HookVeto("protected by policy")

    hook_registry.register("page.delete", "test.veto", veto)
    with pytest.raises(HookVeto, match="protected by policy"):
        hooks_helpers.emit_page_before_delete(page_id=1, actor=None)
    assert fired == []


def test_isolated_and_propagating_error_policies():
    """Isolation continues after a failure; propagation aborts the pipeline."""
    hook_registry.add_spec(
        HookSpec(
            name="test.isolated_action",
            kind=HookKind.ACTION,
            description="",
            error_policy=ErrorPolicy.ISOLATE,
        )
    )
    calls: list[str] = []

    def fail(**_):
        """Raise before the next listener."""
        raise RuntimeError("boom")

    hook_registry.register("test.isolated_action", "fail", fail)
    hook_registry.register("test.isolated_action", "ok", lambda **_: calls.append("ok"))
    hook_registry.emit("test.isolated_action")
    assert calls == ["ok"]

    hook_registry.add_spec(
        HookSpec(name="test.propagating_action", kind=HookKind.ACTION, description="")
    )
    hook_registry.register("test.propagating_action", "fail", fail)
    with pytest.raises(RuntimeError, match="boom"):
        hook_registry.emit("test.propagating_action")


def test_unknown_hook_name_is_rejected_and_fails_check(capsys):
    """An undeclared spec raises and leaves a diagnostic for ``plugins --check``."""
    with pytest.raises(UnknownHookError, match="does.not.exist"):
        hook_registry.register("does.not.exist", "typo", lambda **_: None)
    with pytest.raises(CommandError):
        call_command("plugins", "--check")
    assert "unknown_spec" in capsys.readouterr().err


def test_bad_signature_is_rejected_and_fails_check(capsys):
    """A handler that cannot accept the documented keywords is rejected."""
    with pytest.raises(HookRegistrationError, match="does not accept"):
        hook_registry.register("page.edited", "test.bad-signature", lambda event: None)
    with pytest.raises(CommandError):
        call_command("plugins", "--check")
    assert "signature" in capsys.readouterr().err


def test_filter_requires_a_positional_value_parameter():
    """A filter handler must be able to receive the current value positionally."""
    hook_registry.add_spec(
        HookSpec(
            name="test.value_filter",
            kind=HookKind.FILTER,
            description="",
            parameters=("value",),
        )
    )
    with pytest.raises(HookRegistrationError, match="first positional"):
        hook_registry.register("test.value_filter", "kwonly", lambda **_: None)


def test_filter_rejects_a_positional_only_contract_keyword():
    """A non-value filter parameter passed by keyword cannot be positional-only.

    Regression for the false negative ``def h(value, content_model, /, **kwargs)``:
    registration accepted it, but the call bound the keyword into ``**kwargs`` and
    left ``content_model`` unbound, raising ``TypeError`` at run time.
    """
    hook_registry.add_spec(
        HookSpec(
            name="test.positional_only_filter",
            kind=HookKind.FILTER,
            description="",
            parameters=("value", "content_model", "page"),
        )
    )

    def handler(value, content_model, /, **kwargs):
        """Declare a contract keyword parameter as positional-only."""

    with pytest.raises(HookRegistrationError, match="positional-only"):
        hook_registry.register("test.positional_only_filter", "bad", handler)


def test_parser_before_parse_rejects_positional_only_content_model():
    """The reported parser filter false negative is rejected at registration."""

    def handler(value, content_model, /, **kwargs):
        """Cannot receive ``content_model`` by keyword."""

    with pytest.raises(HookRegistrationError, match="content_model"):
        hook_registry.register("parser.before_parse", "bad", handler)


def test_filter_accepts_keyword_capable_contract_parameters():
    """Every parameter after the value may be positional-or-keyword."""
    hook_registry.add_spec(
        HookSpec(
            name="test.valid_filter",
            kind=HookKind.FILTER,
            description="",
            parameters=("value", "content_model", "page"),
        )
    )

    def handler(value, content_model, page):
        """Accept each documented parameter by position or keyword."""
        return value

    implementation = hook_registry.register("test.valid_filter", "good", handler)
    assert implementation.spec == "test.valid_filter"


def test_first_result_requires_keyword_capable_contract_parameters():
    """First-result handlers are called by keyword, so no parameter may be positional-only."""

    def good(*, key, context):
        """Accept both documented keywords."""
        return None

    hook_registry.register("extension.lookup", "good", good)

    def bad(key, /, **kwargs):
        """Declare a contract keyword as positional-only."""
        return None

    with pytest.raises(HookRegistrationError, match="positional-only"):
        hook_registry.register("extension.lookup", "bad", bad)


def test_action_rejects_required_parameters_the_contract_does_not_provide():
    """Actions are keyword calls; an extra required parameter fails at startup."""
    hook_registry.add_spec(
        HookSpec(
            name="test.action_extra",
            kind=HookKind.ACTION,
            description="",
            parameters=("event",),
        )
    )

    def handler(event, surprise):
        """Require a parameter the hook never passes."""

    with pytest.raises(HookRegistrationError, match="does not provide"):
        hook_registry.register("test.action_extra", "extra", handler)


def test_declared_kind_must_match_the_spec(capsys):
    """A listener that declares the wrong semantics is rejected."""
    with pytest.raises(HookRegistrationError, match="declares kind"):
        hook_registry.register(
            "page.edited", "test.wrong-kind", lambda **_: None, kind=HookKind.FILTER
        )
    with pytest.raises(CommandError):
        call_command("plugins", "--check")
    assert "kind_mismatch" in capsys.readouterr().err

    # A matching string declaration is accepted.
    hook_registry.register(
        "email.send",
        "test.string-kind",
        lambda value, **_: value,
        kind="filter",
    )
    hook_registry.unregister("email.send", "test.string-kind")


def test_duplicate_identity_fails_check_but_idempotent_registration_does_not(capsys):
    """Replacing an identity with a different callback is reported; identity is not."""
    hook_registry.register("page.edited", "test.duplicate", lambda **_: None, plugin="first")
    hook_registry.register("page.edited", "test.duplicate", lambda **_: None, plugin="second")
    with pytest.raises(CommandError):
        call_command("plugins", "--check")
    assert "duplicate" in capsys.readouterr().err
    hook_registry.unregister("page.edited", "test.duplicate")
    hook_registry.clear_diagnostics()

    def stable(**_):
        """Do nothing; the same object is registered twice."""

    hook_registry.register("page.edited", "test.idempotent", stable)
    hook_registry.register("page.edited", "test.idempotent", stable)

    class Bound:
        """Provide a bound method for the idempotency check."""

        def handler(self, **_):
            """Do nothing."""

    bound = Bound()
    hook_registry.register("page.edited", "test.bound", bound.handler)
    hook_registry.register("page.edited", "test.bound", bound.handler)
    # No CommandError: idempotent AppConfig.ready() behavior stays green, even
    # when a fresh bound-method object is created on each registration.
    call_command("plugins", "--check", stdout=StringIO())


def test_requires_provider_spec_fails_until_a_listener_exists(capsys):
    """A contract that demands a provider is validated after setup."""
    hook_registry.add_spec(
        HookSpec(
            name="test.required_provider",
            kind=HookKind.FIRST,
            description="Provider is mandatory.",
            parameters=("key",),
            requires_provider=True,
        )
    )
    with pytest.raises(CommandError):
        call_command("plugins", "--check")
    assert "missing_provider" in capsys.readouterr().err

    hook_registry.register("test.required_provider", "provider", lambda key, **_: "ok")
    call_command("plugins", "--check", stdout=StringIO())


def test_filter_return_type_is_enforced():
    """A non-None filter result must match the documented return type."""
    hook_registry.add_spec(
        HookSpec(
            name="test.typed_filter",
            kind=HookKind.FILTER,
            description="",
            parameters=("value",),
            return_type=dict,
        )
    )
    hook_registry.register("test.typed_filter", "wrong", lambda value, **_: "not-a-mapping")
    with pytest.raises(HookResultError, match="requires dict"):
        hook_registry.apply_filters("test.typed_filter", {"value": 1})

    hook_registry.add_spec(
        HookSpec(
            name="test.isolated_typed_filter",
            kind=HookKind.FILTER,
            description="",
            parameters=("value",),
            return_type=str,
            error_policy=ErrorPolicy.ISOLATE,
        )
    )
    hook_registry.register("test.isolated_typed_filter", "wrong", lambda value, **_: 42)
    hook_registry.register("test.isolated_typed_filter", "ok", lambda value, **_: f"{value}!")
    assert hook_registry.apply_filters("test.isolated_typed_filter", "x") == "x!"


def test_check_fails_when_a_plugin_setup_uses_an_unknown_hook(settings):
    """Non-strict setup failures are surfaced by ``plugins --check``."""
    settings.DJANKI_PLUGIN_STRICT = False
    load_plugins(targets=["apps.extension.test_hooks_completion.UnknownHookPlugin"])
    entry = next(item for item in registered_plugins() if item.name == "reference.unknown")
    assert entry.error is not None
    assert "Unknown hook" in entry.error
    with pytest.raises(CommandError):
        call_command("plugins", "--check")


def test_entry_point_discovery_can_be_disabled(settings):
    """``DJANKI_PLUGIN_ENTRY_POINTS=False`` skips the ``djanki.plugins`` group."""
    settings.DJANKI_PLUGIN_ENTRY_POINTS = False
    load_plugins()
    assert registered_plugins() == ()


def test_hooks_json_reports_typed_metadata_and_implementation_order():
    """``plugins --hooks --json`` exposes arguments, returns and listener order."""
    _load(ReferencePlugin())
    output = StringIO()
    call_command("plugins", "--hooks", "--json", stdout=output)
    payload = json.loads(output.getvalue())

    spec = next(item for item in payload["hooks"] if item["name"] == "revision.before_create")
    assert spec["kind"] == "filter"
    assert [parameter["name"] for parameter in spec["parameters"]] == [
        "value",
        "page_id",
        "actor",
        "base_revid",
        "content_model",
    ]
    assert all(parameter["description"] for parameter in spec["parameters"])
    assert spec["return_type"] == "dict"
    assert spec["return_description"]
    assert spec["since"] == "1.1"

    names = [item["name"] for item in spec["implementations"]]
    assert "reference.comment" in names
    priorities = [item["priority"] for item in spec["implementations"]]
    assert priorities == sorted(priorities)


def test_hooks_text_reports_arguments_and_returns():
    """The human-readable ``--hooks`` output documents the signature."""
    _load(ReferencePlugin())
    output = StringIO()
    call_command("plugins", "--hooks", stdout=output)
    text = output.getvalue()
    assert "revision.before_create (filter)" in text
    assert "args:" in text
    assert "value:" in text
    assert "returns: dict" in text


def test_legacy_hook_api_still_delegates_to_the_registry():
    """The pre-plugin ``register_hook``/``dispatch_hook`` surface keeps working."""
    from apps.core.hooks import dispatch_hook, register_hook

    seen: list[str] = []

    def legacy(*, event, **_) -> None:
        """Record the event."""
        seen.append(event)

    register_hook("page.edited", "test.legacy", legacy)
    dispatch_hook(
        "page.edited",
        event="page.edited",
        target_type="page",
        target_id=1,
        actor=None,
        target_title="Title",
        reason="",
        details={},
    )
    assert seen == ["page.edited"]


def test_registry_replacement_keeps_its_slot_among_equal_priorities():
    """Replacing a name preserves ordering for idempotent ready() calls."""
    registry = HookRegistry()
    registry.add_spec(HookSpec(name="test.order", kind=HookKind.ACTION, description=""))
    calls: list[str] = []
    registry.register("test.order", "first", lambda **_: calls.append("first"))
    registry.register("test.order", "second", lambda **_: calls.append("second"))
    registry.register("test.order", "first", lambda **_: calls.append("first-again"))
    registry.emit("test.order")
    assert calls == ["first-again", "second"]
