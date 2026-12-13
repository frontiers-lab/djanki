# Common Tools

`common/` holds cross-package helpers that have no `apps.*` imports:

- `hooks` — the language-neutral typed hook registry, contracts (`HookSpec`,
  `HookKind`, `ErrorPolicy`, `HookVeto`) and the process-wide
  `hook_registry`. Domain apps and plugins register implementations through
  `apps.extension`; the registry itself imports no Django model.
- `utils.actor_name` — the display name or IP used for revision and operation authors.
- `admin` — read-only admin base classes shared by app admin registrations.
- `zh_variant` — Chinese variant normalization, `zhconv` text conversion,
  MediaWiki `-{...}-` markup/rule handling, and text-node-only HTML conversion.
  It imports no Django model; request/catalogue helpers read Django lazily.

Domain-specific helpers stay with their owning app:

- Title normalization: `apps/core/titles.py`
- Permissions: `apps/core/permissions.py`
- Read selectors: `apps/core/selectors.py`
- Content canonicalization: `apps/core/services/content.py`
- Hook emission payloads: `apps/core/services/hooks_helpers.py`

`common/hooks.py` is the contract layer, not an event bus: hooks run
synchronously in the caller's transaction, and durable cross-process delivery
belongs to the outbox (`docs/contracts/events-v1.md`). The versioned contract is
`docs/contracts/hooks-v1.md`; the plugin host lives in `apps/extension`.

`infrastructure/` at the repository root is still an empty placeholder for
deployment and extraction work (for example the Go read/gateway tier). Move a helper
into `common/` only when it is genuinely shared by multiple apps and has no domain
dependency; move code into `infrastructure/` only when it belongs to deployment
rather than the domain.
