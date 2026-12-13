# Hooks v1

- **Status:** Stable
- **Version:** 1.1 (v1 contracts remain unchanged; v1.1 adds typed
  service-boundary contracts and diagnostics)
- **Owner:** `common/hooks.py` (registry), `apps/extension` (plugin host)
- **Conformance:** `apps/extension/tests.py`,
  `apps/extension/test_hooks_completion.py`

Hooks v1 is the in-process extension contract between the domain, the web UI and
plugins. It is deliberately not an HTTP contract and not a durable event bus:
handlers run synchronously in the caller's transaction or render path. Durable
cross-process delivery uses the outbox contract ([events-v1](events-v1.md)).

## Hook specification

A contract is a `HookSpec`:

| Field | Meaning |
| --- | --- |
| `name` | Stable dotted identifier, e.g. `page.edited` |
| `kind` | `action`, `filter` or `first` |
| `parameters` | Keyword names every handler must accept (filters also receive the first name positionally) |
| `parameter_docs` | Human-readable description of each parameter |
| `return_type` | Runtime-enforced type for non-`None` filter/first results |
| `return_description` | Human-readable return contract |
| `error_policy` | `propagate` (default) or `isolate` |
| `requires_provider` | `plugins --check` fails when no listener is registered |
| `since` | Contract version that introduced the spec |
| `description` | Human-readable purpose shown by `manage.py plugins --hooks` |

Applications may add specs at import time. The v1 action specs are
`operation`, `page.*`, `user.*`, `file.*` and `interface.message_saved`; the v1
filters are `interface.text`, `render.html` and `search.query`. The v1.1
service-boundary contracts are listed below.

## Call semantics

### Action

```python
hook_registry.emit("page.edited", event="page.edited", ...)
```

Handlers receive the declared keywords and return nothing. They run in ascending
priority order; equal priorities keep registration order. A handler that raises
propagates by default, which rolls back the surrounding domain transaction. An
`isolate` spec logs the failure and continues. A before-action listener raises
`HookVeto` to abort the operation deliberately; services translate it into their
own domain error.

### Filter

```python
new_value = hook_registry.apply_filters(
    "interface.text", value, key="Edit", language="en", params={}
)
```

The first documented parameter is the current value and is passed positionally;
every remaining documented parameter is passed by keyword. Handlers return a
replacement or `None` to leave the value unchanged. A non-`None` result must match
`return_type`; `HookResultError` is raised under `propagate` and the listener is
logged and skipped under `isolate`. The final value is returned to the caller.

### First result

```python
answer = hook_registry.first_result("extension.lookup", key="x", context={})
```

First-result handlers are called entirely with keyword arguments. Handlers return
a value or `None`; the first non-`None` result wins and later handlers are skipped.
The result type is checked like a filter result.

## Service-boundary contracts

v1.1 adds per-event payloads where a feature needs to transform or veto one
operation. Names are consistent with the existing lifecycle registry, and the
old after-the-fact actions remain for compatibility.

| Hook | Kind | Parameters | Return |
| --- | --- | --- | --- |
| `revision.before_create` | filter | `value`, `page_id`, `actor`, `base_revid`, `content_model` | draft mapping |
| `revision.after_create` | action | `page_id`, `revision_id`, `revision_number`, `actor`, `summary`, `content_model`, `slots` | none |
| `page.delete` | action | `page_id`, `actor`, `reason`, `base_revid`, `revision_id` | none; raise `HookVeto` to abort |
| `page.restore` | action | `page_id`, `actor`, `reason`, `base_revid`, `revision_id` | none; raise `HookVeto` to abort |
| `block.create` | action | `actor`, `target`, `target_type`, `reason`, `expires_at`, `autoblock` | none; raise `HookVeto` to abort |
| `block.lift` | action | `actor`, `target`, `target_type`, `reason` | none; raise `HookVeto` to abort |
| `protection.change` | action | `page_id`, `actor`, `action`, `level`, `expires_at`, `cascade`, `reason` | none; raise `HookVeto` to abort |
| `tag.apply` | action | `revision_id`, `tags`, `actor`, `reason` | none |
| `tag.remove` | action | `revision_id`, `tags`, `actor`, `reason` | none |
| `email.send` | filter | `value`, `actor`, `kind` | envelope mapping; raise `HookVeto` to block |
| `rollback.perform` | action | `page_id`, `actor`, `target_user`, `revision_id`, `reverted_revision_ids`, `summary` | none |
| `parser.before_parse` | filter | `value`, `content_model`, `page`, `context_title`, `user` | source string |
| `renderer.before_render` | filter | `value`, `content_model`, `page`, `context_title`, `user` | source string |
| `extension.lookup` | first | `key`, `context` | first non-`None` value |

`apps/core/services/hooks_helpers.py` is the canonical emitter for these
payloads.

### Emission status and veto semantics (phase E2)

| Hook | Fired from | Payload | Veto / failure |
| --- | --- | --- | --- |
| `revision.before_create` | `create_revision` after the page lock and `base_revid` check, before any row is written | draft plus `page_id`, `actor`, `base_revid`, `content_model` | `HookVeto` → `HookVetoed`; no revision, slot or tag row is written |
| `revision.after_create` | `create_revision` after slots, page pointer, tags and projections | typed slots mapping (`role` → canonical text) | a raise rolls the revision back |
| `page.delete` | `delete_page` immediately before projections are released and `is_deleted` is set | typed payload | `HookVeto` → `HookVetoed` |
| `page.restore` | `restore_page` before projections are rebuilt and `is_deleted` is cleared | typed payload | `HookVeto` → `HookVetoed` |
| `block.create`, `block.lift` | `block_user`, `unblock_user`, `unblock_ip` before the row change | typed payload | `HookVeto` → `InvalidBlock` |
| `protection.change` | `protect_page` once per requested action immediately before its mutation | typed payload | `HookVeto` → `HookVetoed`; earlier actions in the same request roll back |
| `tag.apply`, `tag.remove` | `apply_revision_tags` / `remove_revision_tags` after rows change | names newly written / actually removed | a raise aborts the caller's transaction |
| `email.send` | every outbound message in `apps/user/services/email.py` | envelope with `to`, `subject`, `body`, `from_email`, `reply_to`, `headers`, plus `actor` and `kind` | `HookVeto` → `EmailUnavailable`; an empty `to` suppresses delivery |
| `rollback.perform` | `rollback_page` after the restoring revision is durable | typed payload | a raise rolls back |
| `parser.before_parse`, `renderer.before_render` | declared; wired by the parser/render workstream | source string | `HookVeto` aborts the parse/render |

`revision.before_create` and `email.send` are the transforming filters in this
group. `create_revision` reuses the caller's `Content` rows when the draft is
unchanged, re-canonicalizes changed slot text, and runs `validate_properties` on
a changed properties object, so a transformed draft still passes ordinary
validation. `email.send` can rewrite recipients, subject, body, sender,
`reply_to` and headers (the last two switch delivery to `EmailMessage`), suppress
the message with an empty recipient list, or veto it.

The old after-the-fact lifecycle actions (`page.created`, `page.deleted`,
`page.protected`, `user.blocked`, …) still fire through `emit_operation`, so a
service may emit both the typed before/after contract and the generic envelope.

## Registration rules

- A registration name is stable and unique per spec. Replacing the same callable,
  plugin, priority and kind is idempotent and keeps its position among equal
  priorities; replacing it with a different callable, plugin or priority records a
  `duplicate` diagnostic.
- Registration validates the callable's signature against the spec's
  `parameters`. A filter must accept the first parameter positionally (or declare
  `*args`) and every other parameter by keyword; an action or first-result handler
  must accept every parameter by keyword. `**kwargs` accepts unknown keywords but
  does not make a positional-only parameter callable by name.
- A registration may declare a `kind`; a declaration that disagrees with the spec
  is rejected.
- Unknown spec names raise `UnknownHookError`.
- Failed registrations and contracts marked `requires_provider` without a
  listener appear as `HookDiagnostic` entries, which `manage.py plugins --check`
  reports with a non-zero exit.
- The registry is process-local and populated at startup. It is not persisted and
  not shared between workers.

## Plugin manifest

A plugin implements the manifest shape:

```python
class Plugin:
    name: str
    version: str
    description: str
    requires: tuple[str, ...]
    def setup(self, api: PluginAPI) -> None: ...
```

`PluginAPI.register(spec, callback, name=None, priority=0, kind=None)` is the
only required registration surface; `PluginAPI.implementing(obj)` registers
`@hookimpl`-marked methods (which may also declare `kind`). `requires` is a list
of plugin names and setup is topologically ordered.

## Loading paths

1. Django `AppConfig.ready()` calls the API directly.
2. `DJANKI_PLUGINS` lists `module:PluginClass` or `module:setup`.
3. Installed packages publish the `djanki.plugins` entry-point group.

`DJANKI_PLUGIN_DISABLED` skips by manifest name, `DJANKI_PLUGIN_ENTRY_POINTS`
toggles discovery and `DJANKI_PLUGIN_STRICT` (default on) makes import, ordering
or setup failures fatal.

## Compatibility

`apps.core.hooks.register_hook`, `dispatch_hook`, `registered_hooks`,
`unregister_hook` and `emit_operation` are version-1 compatibility APIs. They
delegate to the same registry with the `legacy` plugin label and default priority.
v1.1 only adds specs, fields and diagnostics; existing v1 registrations and
emissions are unchanged.

## Conformance

`apps/extension/tests.py` covers:

- priority ordering, replacement position and `@hookimpl` registration;
- dependency ordering, missing dependencies and strict setup failure;
- signature validation and isolated failures;
- filter `None` semantics, search-query rewriting and HTML post-processing;
- entry-point discovery, the `plugins` command and JSON diagnostics.

`apps/extension/test_hooks_completion.py` covers:

- the v1.1 contract table (kind, arguments, return types);
- argument/return documentation in `--hooks` and `--json`;
- unknown names, bad signatures, wrong kinds, duplicate identities and
  `requires_provider` diagnostics with `--check` exit codes;
- filter and first-result return-type enforcement under both error policies;
- the reference plugin's filter/action ordering, first-result short-circuit and
  `HookVeto` abort path;
- legacy `register_hook`/`dispatch_hook` delegation.

`apps/extension/test_hooks_service_boundaries.py` covers the phase E2 wiring
through the services: a reference plugin observes every typed payload; revision
draft transforms persist; revision, page-delete, page-restore and protection
vetoes roll back; tag hooks fire only for actual writes; every email kind passes
the envelope filter; and both priority threading and the propagating error
policy still hold.

The generated interface message registry is checked separately by
`apps/interface/tests/test_messages.py` and `extract_interface_messages --check`.
