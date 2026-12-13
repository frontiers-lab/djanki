# ADR 0030: Typed hook completion and plugin-host hardening

- **Status:** Accepted
- **Date:** 2026-12-13
- **Extends:** [ADR 0020](0020-typed-hooks-and-plugin-host.md)
- **Contract:** [hooks-v1](../contracts/hooks-v1.md)

## Context

ADR 0020 introduced a typed registry with `action`, `filter` and `first` kinds,
priority ordering and a manifest-based plugin host. In practice most of the
registry remained thin:

- fourteen lifecycle actions shared one generic `operation` envelope
  (`event`, `target_type`, `target_id`, `actor`, `target_title`, `reason`,
  `details`), so a listener could not see a revision draft, an email envelope or
  a rollback's reverted revisions;
- there was no `first` contract in production, and `first_result` had no
  conformance test;
- registration checked keyword names but not whether a filter listener could
  receive the value positionally, whether a declared kind matched the spec, or
  whether a listener returned the documented type;
- `manage.py plugins --check` only looked at plugin manifests, so a typo'd hook
  name or a bad listener signature discovered during a non-strict setup was
  invisible;
- replacing a registration identity with a different callback silently changed
  the pipeline.

The follow-up program adds change tags, block parity, protection changes, email
rules, rollback and parser/render extensions. Those features need before/after
boundaries and veto points, not only an after-the-fact operation log.

## Decision

### Add per-event service-boundary contracts

Hooks v1.1 adds the following contracts to `common/hooks.py`:

| Contract | Kind |
| --- | --- |
| `revision.before_create` | filter |
| `revision.after_create` | action |
| `page.delete` / `page.restore` | action |
| `block.create` / `block.lift` | action |
| `protection.change` | action |
| `tag.apply` / `tag.remove` | action |
| `email.send` | filter |
| `rollback.perform` | action |
| `parser.before_parse` / `renderer.before_render` | filter |
| `extension.lookup` | first |

Names follow the existing dotted, lower-case registry style. The old lifecycle
actions remain unchanged: a service may emit `page.delete` before a mutation and
`page.deleted` after it. Before-actions abort by raising `HookVeto`, which
escapes `emit` and therefore rolls back the caller's `transaction.atomic()`
block. Filters veto by raising too, because returning `None` already means
"leave the value unchanged".

Each spec now carries `parameter_docs`, `return_type`, `return_description`,
`requires_provider` and `since`. `apps/core/services/hooks_helpers.py` builds the
canonical payloads so feature services add one call instead of duplicating
dictionary shapes.

### Harden registration and validation

- `HookSpec.return_type` is enforced at runtime for non-`None` filter and
  first-result values (`HookResultError` under `propagate`, logged skip under
  `isolate`).
- Filters and first-result hooks must accept their first documented parameter
  positionally; actions must not require parameters the contract never passes.
- A registration may declare its `kind`; a mismatch is rejected.
- Re-registering the same callable/plugin/priority/kind is idempotent, preserving
  `AppConfig.ready()` behavior. Replacing an identity with different content
  records a `duplicate` diagnostic.
- Rejected registrations and `requires_provider` contracts without listeners are
  accumulated as `HookDiagnostic` values.
- `manage.py plugins --check` fails on disabled/failed plugins and on every
  diagnostic; `--hooks` and `--json` expose kind, arguments, return type and
  listeners in priority order.

### Keep the trust model

Plugins remain trusted in-process deployment code. No sandbox, runtime
installation or dynamic loading of user-supplied Python is introduced. Hooks are
synchronous; durable delivery remains the outbox's job.

## Consequences

- Feature services can expose a typed before/after boundary and a documented
  veto path without changing access control or the outbox.
- A typo'd hook name, a signature mismatch, a wrong kind, a duplicate identity or
  a missing required provider now fails `manage.py plugins --check` with a clear
  message rather than silently doing nothing.
- Filter type enforcement is a runtime check, not static analysis; a plugin that
  returns the wrong type fails at the call site with the hook and listener name.
- Existing v1 plugins and the legacy `register_hook` surface keep working.
- The registry is still process-local and diagnostics are not persisted; a fresh
  worker must fail on its own startup or check run.

## Phase E2 wiring

The contracts ship here; the services that own each mutation wire them after the
feature branches merge. The helpers in `apps/core/services/hooks_helpers.py` are
the intended call sites:

- `create_revision` — `apply_revision_before_create` before slot canonicalization,
  `emit_revision_after_create` after projections.
- `delete_page` / `restore_page` — `emit_page_before_delete` /
  `emit_page_before_restore` inside the transaction.
- `block_user` / `unblock_user` / `unblock_ip` — `emit_block_before_create` /
  `emit_block_before_lift`.
- `protect_page` — `emit_protection_before_change`.
- the change-tag service — `emit_tags_applied` / `emit_tags_removed`.
- the email service — `filter_email_envelope` before `send_mail`.
- the rollback service — `emit_rollback_performed`.
- the page render/preview/API parse paths — `apply_parser_before_parse` before
  template expansion and `apply_renderer_before_render` before HTML rendering.

### E2 implementation note (2026-12-13)

The service-boundary wiring is complete for the domain services:

- `create_revision` runs `revision.before_create` after the page lock and
  `base_revid` check. The draft starts from the caller's `Content` rows; unchanged
  values reuse them, changed main/properties/comment values are re-canonicalized
  and `validate_properties` runs on a changed properties object, so a transformed
  draft still passes ordinary validation. `revision.after_create` fires after
  slots, the page pointer, change tags and projections, with a `role → text` slot
  map.
- `delete_page` and `restore_page` emit `page.delete` / `page.restore` inside the
  transaction immediately before the mutation.
- `protect_page` emits `protection.change` once per requested action immediately
  before its row is created, updated or deleted.
- `apply_revision_tags` / `remove_revision_tags` emit `tag.apply` / `tag.remove`
  only when a row is actually written or removed.
- Every outbound message in `apps/user/services/email.py` (confirmation,
  password reset, new device, protection expiry, user-to-user) passes
  `filter_email_envelope`. Recipients, subject, body, sender, `reply_to` and
  headers are replaceable; an empty recipient list suppresses delivery.
- The block and rollback services already used `emit_block_before_create` /
  `emit_block_before_lift` / `emit_rollback_performed`; no duplicate emission was
  added.

A veto is translated at the service edge: `HookVetoed` (core revision/page/
protection services), `InvalidBlock` (block service) and `EmailUnavailable`
(email service). The `parser.before_parse` and `renderer.before_render` filters
belong to the parser/render workstream and remain unwired here.
`apps/extension/test_hooks_service_boundaries.py` proves observation, transform,
veto rollback, tag idempotence, all email kinds, priority threading and the
propagating error policy through the services.

## Rejected alternatives

- **Make every new hook an action.** Actions cannot transform a draft or an
  email envelope, and there is no place to express a documented return type.
- **Return `False` from filters to veto.** `None` already means "unchanged";
  overloading it would break every existing filter. An explicit `HookVeto`
  exception is unambiguous and composes with Django transactions.
- **Static signature/type analysis at registration.** Plugins are ordinary Python
  objects, frequently decorated or wrapped; runtime checks are the only reliable
  contract enforcement.
- **Persist diagnostics in the database.** Hooks are process-local by design;
  persisting registration failures would imply a durable event bus the project
  deliberately does not have.
- **A sandbox or runtime plugin installation.** Untrusted code execution is a
  security boundary this project does not take on.

## Follow-up work

- Wire the emission helpers in phase E2 and add service-level tests proving
  rollback on veto.
- Add an out-of-tree example plugin package with an entry-point integration test.
- Consider a read-only diagnostics endpoint for interface administrators.
