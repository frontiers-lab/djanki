# Extension App

`apps/extension` is the plugin host. It builds on the language-neutral hook
contracts in `common/hooks.py`; the versioned contract is
[hooks-v1](../../contracts/hooks-v1.md) and the design is recorded in
[ADR 0020](../../arch/decisions/0020-typed-hooks-and-plugin-host.md) and
[ADR 0030](../../arch/decisions/0030-typed-hook-completion.md).

## Hook contracts

A `HookSpec` declares a name, a kind, the keyword parameters handlers accept,
per-parameter documentation, the documented return type, an error policy and a
description. Three kinds exist:

- **action** — side effects; `hook_registry.emit(name, **context)` runs handlers
  in priority order, lowest first. Failures propagate by default so a hook inside
  a write transaction rolls the write back. A before-action listener raises
  `HookVeto` to abort the mutation.
- **filter** — value transforms; `apply_filters(name, value, **context)` threads
  a value through handlers. Returning `None` means "leave it unchanged"; a
  non-`None` result must match the documented `return_type`.
- **first** — the first non-`None` result wins and later listeners are skipped.

### Typed service-boundary contracts (hooks v1.1)

The original lifecycle actions fire after a change and share one generic
`operation` envelope. Hooks v1.1 adds per-event payloads at the points where a
feature needs to transform, veto or observe a specific operation.

| Hook | Kind | Arguments | Returns | Fired in phase |
| --- | --- | --- | --- | --- |
| `revision.before_create` | filter | `value` draft, `page_id`, `actor`, `base_revid`, `content_model` | draft mapping | E2 (revision service) |
| `revision.after_create` | action | `page_id`, `revision_id`, `revision_number`, `actor`, `summary`, `content_model`, `slots` | none | E2 (revision service) |
| `page.delete` | action | `page_id`, `actor`, `reason`, `base_revid`, `revision_id` | none; raise `HookVeto` to abort | E2 (page service) |
| `page.restore` | action | `page_id`, `actor`, `reason`, `base_revid`, `revision_id` | none; raise `HookVeto` to abort | E2 (page service) |
| `block.create` | action | `actor`, `target`, `target_type`, `reason`, `expires_at`, `autoblock` | none; raise `HookVeto` to abort | E2 (block service) |
| `block.lift` | action | `actor`, `target`, `target_type`, `reason` | none; raise `HookVeto` to abort | E2 (block service) |
| `protection.change` | action | `page_id`, `actor`, `action`, `level`, `expires_at`, `cascade`, `reason` | none; raise `HookVeto` to abort | E2 (protection service) |
| `tag.apply` | action | `revision_id`, `tags`, `actor`, `reason` | none | E2 (tag service) |
| `tag.remove` | action | `revision_id`, `tags`, `actor`, `reason` | none | E2 (tag service) |
| `email.send` | filter | `value` envelope, `actor`, `kind` | envelope mapping; raise `HookVeto` to block | E2 (email service) |
| `rollback.perform` | action | `page_id`, `actor`, `target_user`, `revision_id`, `reverted_revision_ids`, `summary` | none | E2 (rollback service) |
| `parser.before_parse` | filter | `value` source, `content_model`, `page`, `context_title`, `user` | source string | E2 (render call sites) |
| `renderer.before_render` | filter | `value` expanded source, `content_model`, `page`, `context_title`, `user` | source string | E2 (render call sites) |
| `extension.lookup` | first | `key`, `context` | first non-`None` value | available to any feature |

`apps/core/services/hooks_helpers.py` builds the canonical payloads and guards
each contract so phase E2 only needs a one-line call at the service boundary. It
imports no models and performs no permission checks.

The lifecycle actions (`page.created`, `page.edited`, `page.moved`,
`page.merge_history`, `page.deleted`, `page.restored`, `page.protected`,
`page.patrolled`, `user.blocked`, `user.unblocked`, `user.rights_changed`,
`file.uploaded`, `file.moved`, `file.deleted`, `file.restored`,
`interface.message_saved` and the normalized `operation`) remain unchanged for
backwards compatibility. Before-hooks
and after-hooks are additive: a service may emit both `page.delete` (before) and
`page.deleted` (after).

Phase E2 wires every core service boundary. A veto from a before-action is
translated at the service edge so callers see a domain error: `HookVetoed`
(revision, page and protection services), `InvalidBlock` (block service) or
`EmailUnavailable` (email). After-the-fact listeners still propagate their own
exception, which rolls back the enclosing transaction. The parser/render filters
remain for the workstream that owns those call sites.

## Audit: declared vs fired

Every declared contract, where it currently fires and whether its payload is
specific to the event.

### Actions

| Spec | Fired from | Payload |
| --- | --- | --- |
| `operation` | every `emit_operation` call | generic envelope |
| `page.created` | `apps/core/services/pages.py:create_page` | generic envelope |
| `page.edited` | `apps/core/services/pages.py:edit_page` | generic envelope |
| `page.moved` | `apps/core/services/moves.py` (move and swap paths) | generic envelope |
| `page.merge_history` | `apps/core/services/moves.py:merge_history` | generic envelope (source page, moved count, cutoff) |
| `page.deleted` | `apps/core/services/pages.py:delete_page` | generic envelope |
| `page.restored` | `apps/core/services/pages.py:restore_page` | generic envelope |
| `page.protected` | `apps/core/services/protection.py:protect_page` | generic envelope |
| `page.patrolled` | `apps/core/services/patrol.py:patrol_revision` | generic envelope |
| `user.blocked` | `apps/user/services/blocks.py:block_user` | generic envelope |
| `user.unblocked` | `apps/user/services/blocks.py:unblock_user`, `unblock_ip` | generic envelope |
| `user.rights_changed` | `apps/user/services/rights.py:change_user_rights` | generic envelope |
| `file.uploaded` | `apps/file/services/files.py:upload_file` | generic envelope |
| `file.moved` | `apps/file/services/files.py:move_file` | generic envelope |
| `file.deleted` | `apps/file/services/files.py:delete_file` | generic envelope |
| `file.restored` | `apps/file/services/files.py:restore_file` | generic envelope |
| `interface.message_saved` | `apps/interface/services/projection.py` (direct `emit`) | generic envelope, no operation-log row |
| `revision.after_create` | `apps/core/services/revisions.py:create_revision` | typed payload |
| `page.delete`, `page.restore` | `apps/core/services/pages.py:delete_page` / `restore_page` | typed payload |
| `block.create`, `block.lift` | `apps/user/services/blocks.py` (block/lift paths) | typed payload |
| `protection.change` | `apps/core/services/protection.py:protect_page` (one per action) | typed payload |
| `tag.apply`, `tag.remove` | `apps/core/services/tags.py:apply_revision_tags` / `remove_revision_tags` | typed payload |
| `rollback.perform` | `apps/core/services/rollback.py:rollback_page` | typed payload |

### Filters and first-result hooks

| Spec | Fired from | Returns |
| --- | --- | --- |
| `interface.text` | `apps/interface/services/messages.py:resolve_interface_text` | `str` |
| `render.html` | `apps/webui/views/{pages,navigation}.py`, `apps/api/mediawiki/views.py:parse` | `str` |
| `search.query` | `apps/search/services/index.py:search_documents` | `str` |
| `revision.before_create` | `apps/core/services/revisions.py:create_revision` | `dict` |
| `email.send` | `apps/user/services/email.py` (every outbound message) | `dict` |
| `parser.before_parse` | not yet fired (parser/render workstream) | `str` |
| `renderer.before_render` | not yet fired (parser/render workstream) | `str` |
| `extension.lookup` (`first`) | not yet fired; reference plugin and tests only | any non-`None` value |

### Untyped or generic contracts

- The fourteen pre-v1.1 lifecycle actions all share one `_OPERATION_PARAMETERS`
  envelope (`event`, `target_type`, `target_id`, `actor`, `target_title`,
  `reason`, `details`). They are typed by name and error policy, not by a
  per-event payload; plugins should treat the envelope as documentation-only.
- `interface.message_saved` is a plugin-facing event emitted directly rather than
  through `emit_operation`, so it deliberately creates no second operation-log
  row.
- No code path fires a hook name that `BUILTIN_SPECS` does not declare; the
  registry rejects unknown names at registration.

### Listener registration paths

1. `apps/user/apps.py` — legacy `register_hook` for `user.autoconfirm` and
   `user.watch` on `page.created`/`page.edited`.
2. `apps/special/apps.py` — legacy `register_hook` for `special.operation_log` on
   `operation`.
3. `PluginAPI.register` from a `Plugin.setup` reached by Django `ready()`,
   `DJANKI_PLUGINS` or a `djanki.plugins` entry point.
4. `PluginAPI.implementing` for `@hookimpl`-marked methods.
5. Direct `hook_registry.register` from in-tree code and tests.

## Validation and diagnostics

Registration rejects, with a clear error:

- an unknown hook name (`UnknownHookError`);
- a callback that cannot accept the spec's arguments (`HookRegistrationError`):
  filter handlers must take the first parameter positionally and every other
  documented parameter by keyword, while action and first-result handlers must
  take every documented parameter by keyword;
- an action callback with a required parameter the contract never passes;
- a declared `kind` that disagrees with the spec (`HookRegistrationError`);
- a non-`None` filter/first result of the wrong type (`HookResultError`, or a
  logged skip under `isolate`).

The registry accumulates a `HookDiagnostic` for every rejected registration and
for every `requires_provider` contract with no listener. Re-registering the same
callable, plugin, priority and kind is idempotent; replacing one identity with a
different callback, plugin or priority records a `duplicate` diagnostic.

## Writing a plugin

```python
from apps.extension.plugins import Plugin, hookimpl


class AuditPlugin(Plugin):
    name = "acme.audit"
    version = "1.0.0"
    description = "Record edits in an external audit log."
    requires = ("acme.core",)

    def setup(self, api):
        api.register(
            "page.edited", self.record, name="audit.edit", priority=50,
            kind="action",
        )

    @hookimpl("interface.text", priority=10, kind="filter")
    def decorate(self, value, **_):
        return value

    def record(self, **event):
        ...
```

`PluginAPI.register` labels implementations with the plugin name;
`api.implementing(self)` registers every `@hookimpl`-marked method. Both accept
an optional `kind` declaration that must match the spec.

### Reference plugin

`apps/extension/test_hooks_completion.py` contains `ReferencePlugin`, a runnable
fixture that registers one action, one filter and one first-result listener. The
completion tests use it to prove:

- ascending priority order and stable replacement position;
- filter threading and the documented return type;
- first-result short-circuit and fall-through;
- an action listener vetoing a before-action hook with `HookVeto`;
- `isolate` vs `propagate` error policy;
- `plugins --check` and `--hooks --json` behaviour;
- legacy `register_hook`/`dispatch_hook` delegation.

## Loading

Three paths converge on one registry:

1. a Django app calls `api.register(...)` from its own `AppConfig.ready()`;
2. `DJANKI_PLUGINS` lists `module:PluginClass` or `module:setup` targets;
3. installed packages publish the `djanki.plugins` entry-point group.

Settings:

| Setting | Default | Meaning |
| --- | --- | --- |
| `DJANKI_PLUGINS` | empty | Comma-separated dotted targets loaded at startup |
| `DJANKI_PLUGIN_DISABLED` | empty | Manifest names to skip |
| `DJANKI_PLUGIN_ENTRY_POINTS` | on | Discover the `djanki.plugins` entry-point group |
| `DJANKI_PLUGIN_STRICT` | on | Fail startup when a plugin cannot be imported, ordered or set up |

`requires` names other plugins; setup order is topological and missing, disabled
or cyclic dependencies are errors.

## Introspection

```bash
uv run python manage.py plugins
uv run python manage.py plugins --hooks
uv run python manage.py plugins --json
uv run python manage.py plugins --check
```

`--hooks` shows each spec's kind, arguments, documented return type, error policy
and listeners in priority order. `--json` exposes the same fields as data.
`--check` exits non-zero when any plugin is disabled or failed, or when the
registry reports an unknown spec, bad signature, wrong kind, duplicate identity
or missing required provider.

## Compatibility

`apps.extension.hooks` re-exports the legacy API (`register_hook`,
`dispatch_hook`, `registered_hooks`, `unregister_hook`, `emit_operation`) from
`apps.core.hooks`. It delegates to the typed registry with the `legacy` plugin
label, so the existing `user.autoconfirm`, `user.watch` and
`special.operation_log` observers run unchanged. New code should use the plugin
API.

## Scope and non-goals

- Plugins are trusted deployment code. There is no sandbox, runtime installation
  or dynamic loading of user-supplied Python.
- Hooks are synchronous and in-process. Durable cross-process delivery remains
  the transactional outbox ([events-v1](../../contracts/events-v1.md)).
- Hooks do not change access control; permissions stay in
  `apps.core.permissions`.
