# ADR 0062: Native abuse filter

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

MediaWiki's AbuseFilter extension lets administrators describe edits that look
abusive and react before the edit is saved: warn the editor, refuse the edit,
apply a change tag or record a log entry. Djanki had confirm-edit CAPTCHA, IP
blocks, title/spam blacklists and change tags, but no rule engine over the edit
context.

A direct port is not possible. MediaWiki's filter language is a PHP-like
expression language with variables, functions and memory limits, and the
extension is tightly coupled to MediaWiki's storage and rights model. Importing
an arbitrary expression evaluator would add a new security boundary and a new
dependency. The task requires no new dependency and no arbitrary code execution.

The feature also has to be inert when unused. Every edit runs the
`revision.before_create` hook, so an empty filter table must leave the existing
write path unchanged.

## Decision

### A new app

`apps/abuse` owns definitions, evaluation, logging and the browser UI. It adds
`AbuseFilter` and `AbuseFilterLog` in one migration, `abuse.0001_initial`, and is
listed in `INSTALLED_APPS`. It has no new third-party dependency.

`AbuseFilter` stores `name` (unique), `description`, `enabled`, `rule`, a
comma-separated `actions` list, `warning_message`, `hit_count` and timestamps.
`AbuseFilterLog` is append-only: model-level updates and deletes raise, the
filter FK uses `PROTECT`, and name/rule snapshots preserve history across filter
edits.

### A closed expression language

Rules are parsed by a hand-written tokenizer and recursive-descent parser into an
immutable AST. The grammar combines conditions with `and`, `or`, `not` and
parentheses. Conditions read only the documented edit context:

- text: `title`, `summary`, `added_text`, `removed_text` with `contains`,
  `matches` or `equals`;
- integers: `namespace`, `page_size_delta`, `user_edit_count` with comparisons or
  `in (…)`;
- groups: `user_in_group "name"`.

There are no names, calls, imports, attributes, assignments, loops or I/O in the
language. Rule length, token count and regex length are bounded, and
backreferences are rejected. Text matching and regexes are case-insensitive.

The AST compiles to a process-local cache keyed by filter id plus a fingerprint
of the rule, actions and message. `post_save`/`post_delete` signals invalidate the
entry; the fingerprint protects against a stale entry written by another process.

### Revision-boundary actions

`AbuseConfig.ready()` registers a `revision.before_create` filter and a
`revision.after_create` action on the typed hook registry.

The before-listener runs after the page lock and `base_revid` check. It builds the
edit context, evaluates enabled filters in primary-key order, increments
`hit_count`, writes requested log rows, queues warnings and tags, and raises
`AbuseFilterBlocked` when any matched filter has the `block` action. It never
rewrites the draft. With no enabled filters it returns without building a
context, so the default edit path is unchanged. The after-listener applies queued
tags to the durable revision and emits `tag.apply`.

Actions are a closed set: `warn`, `block`, `tag:<existing-tag>`, `log` and
`log:hidden`. A tag action is validated against the active change-tag registry at
save time; a tag removed later is skipped at runtime so a stale definition cannot
break every edit. Tag application is a system action and does not require the
editor's `core.apply_change_tags` right.

Warnings reach the browser through a `ContextVar` collector started by the edit
view, so neither the hook payload nor the service return type changes. With no
collector (for example the REST API) the warning is not displayed.

### Permissions and UI

Definitions are site-interface configuration: the definition page, including its
listing, requires `core.edit_interface`, checked by the view and again by every
service. The log page needs only `core.read`; hidden rows are visible only to
callers with `core.suppress_page` or superuser status. The routes are
`/special/abuse-filter/` and `/special/abuse-filter/log/`, and both are linked
from the special-page index (the definition link only for interface editors).

## Consequences

- Administrators get the core AbuseFilter workflow without an external service or
  a new dependency, and a rule can never execute code in the web process.
- An unused feature costs one indexed enabled-filter query per revision. Enabled
  rules also query the current main text, group membership and the author's
  revision count once per revision.
- A `block` action raises inside the revision transaction. The revision, hit
  counter and any same-transaction log row roll back; the veto is conveyed by the
  exception rather than a committed blocked-attempt row. A future workstream can
  add an independent audit connection if blocked-attempt persistence is needed.
- The warning collector is request-local and only wired to the browser edit and
  create views. The API reports blocks normally but does not return warnings.
- Regular expressions are trusted administrator input. Bounds and the
  backreference ban reduce obvious pathological cases, but they are not a general
  ReDoS sandbox.
- The language intentionally lacks MediaWiki's full variable/function set,
  throttle and disallow actions, filter testing console and API. Those can be
  added behind the same parser and hook boundary.

## Alternatives considered

- **Execute MediaWiki-format filters in a sandbox.** Rejected: a PHP/language
  runtime, new dependency and a large untrusted-code boundary.
- **Use Python `eval` with a restricted namespace.** Rejected: Python cannot be
  safely restricted in-process, and the requirement explicitly forbids executing
  arbitrary Python.
- **Use Lua (already optional for templates).** Rejected: Lua is an optional
  extra and would still be a general execution surface; rule authors should not
  need a programming runtime.
- **Call an external abuse-filter service.** Rejected: a new deployment
  dependency and a network hop on every edit.
- **Implement only as a plugin.** Rejected: abuse filtering is core wiki
  governance, must work with `DJANKI_PLUGINS` empty, and needs a stable model,
  log and permission surface.
