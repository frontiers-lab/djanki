# Abuse App

`apps/abuse` is Djanki's native equivalent of MediaWiki's AbuseFilter extension.
It stores administrator-defined rules, evaluates them before a revision is
written, and applies a small closed set of actions. The design is recorded in
[ADR 0062](../../arch/decisions/0062-abuse-filter.md).

The app deliberately does not execute Python, Lua, JavaScript or a general
expression evaluator. A rule is parsed into an immutable syntax tree over the
edit context and evaluated in-process; unsupported syntax is rejected at save
time.

## Models

| Model | Purpose |
| --- | --- |
| `AbuseFilter` | One definition: unique `name`, `description`, `enabled`, `rule`, comma-separated `actions`, `warning_message`, `hit_count`, timestamps |
| `AbuseFilterLog` | Append-only match history: filter FK and name snapshot, action, user and name snapshot, page id/title, matched-rule snapshot, JSON details, timestamp, `hidden` |

`AbuseFilterLog.save()` refuses updates of an existing row and `delete()` always
refuses deletion. Corrections are new rows. The `filter` FK uses `PROTECT`, so a
filter with history cannot be removed through the ORM. The log snapshots the
filter name and rule so renaming or editing a definition does not rewrite past
matches.

The app adds one migration, `abuse.0001_initial`, and no dependency outside the
existing project requirements.

## Rule language

The grammar is a conjunction/disjunction tree with negation and parentheses:

```
expression  := or_expr
or_expr     := and_expr ( "or" and_expr )*
and_expr    := unary ( "and" unary )*
unary       := "not" unary | "(" expression ")" | condition
condition   := text_condition | number_condition | group_condition
```

### Fields

| Field | Type | Operators | Meaning |
| --- | --- | --- | --- |
| `title` | text | `contains`, `matches`, `equals`, `=`, `==` | Draft primary title without the namespace prefix |
| `summary` | text | same | Edit summary/comment |
| `added_text` | text | same | Changed lines introduced by the edit |
| `removed_text` | text | same | Changed lines removed by the edit |
| `namespace` | integer | `=`, `==`, `!=`, `<`, `<=`, `>`, `>=`, `in (…)` | Numeric namespace |
| `page_size_delta` | integer | same | UTF-8 byte difference between new and current main text |
| `user_edit_count` | integer | same | Revisions the author already has |
| `user_in_group` | group | `user_in_group "sysop"` or `user_in_group == "sysop"` | Author group membership |

Text `contains` and `equals` fold case. `matches` uses a Python regular
expression compiled with `re.IGNORECASE`, is limited to 500 characters, and
rejects backreferences. Keywords and field names are case-insensitive; string
values keep their case. Strings accept `\"`, `\\`, `\n`, `\t` and `\r`; any other
backslash is preserved so regex escapes such as `\s` and `\b` work.

Examples:

```
title matches "^spam" and namespace = 0
added_text contains "http://" or removed_text matches "<!--"
summary matches "revert" and user_edit_count < 10
user_in_group "autoconfirmed" and page_size_delta > 5000
not (namespace in (8, 828) and user_in_group "sysop")
```

`added_text`/`removed_text` come from a line-oriented
`difflib.SequenceMatcher` over the current and submitted main text. Edits above
2,000 lines fall back to the whole old/new text rather than spending quadratic
time in the hook.

### Safety and compilation

- Parsing is bounded by 8,000 characters, 2,000 tokens, 64 nesting levels and
  500 characters per regex; invalid syntax is rejected before the definition is
  saved.
- The AST is closed: there are no names, calls, imports, attribute access,
  assignments, loops or I/O.
- Regexes still run in the web process, so administrators should keep patterns
  simple. Length and backreference checks bound the most obvious catastrophic
  cases; they are not a general ReDoS sandbox.
- Compiled programs live in a process-local, thread-safe cache keyed by filter
  id plus a `(rule, actions, warning_message)` fingerprint. Django `post_save`
  and `post_delete` signals invalidate the entry, and the fingerprint prevents a
  cross-process edit from serving a stale program indefinitely.

## Actions

`actions` is a comma- or pipe-separated list:

| Action | Behaviour |
| --- | --- |
| `warn` | Allow the edit and show the filter's warning message to a browser editor |
| `block` | Refuse the edit with `AbuseFilterBlocked` (HTTP 403 through the API; a form error in the browser) |
| `tag:<name>` | Apply an existing, active change tag to the new revision |
| `log` | Append a normal `AbuseFilterLog` row |
| `log:hidden` | Append a log row visible only to suppression holders |

An empty action list or an unknown token is rejected. A `tag:` action is
validated when the filter is saved: the tag must exist and be active. At runtime,
if a tag has since been removed or deactivated it is skipped with a warning so a
stale definition cannot break every matching edit. The tag is applied by the
paired after-create listener, never by reusing the editor's own tag permission.

All matched filters increment `hit_count` inside the revision transaction.

## Revision-boundary integration

`apps.abuse.apps.AbuseConfig.ready()` registers two listeners on the shared typed
hook registry:

- `revision.before_create` (filter) builds the edit context, finds enabled
  filters, records hits and log rows, queues warnings/tags and raises
  `AbuseFilterBlocked` when a matched filter blocks. It returns `None`, so the
  draft is never rewritten.
- `revision.after_create` (action) applies the queued tags once the revision and
  its slots are durable, then emits `tag.apply` for newly written applications.

With no enabled filters the before-listener returns after one enabled-filter
query and the ordinary edit path is unchanged. The filter runs after the page
lock and `base_revid` check, so it sees the same optimistic-concurrency state as
the write service. Because the hook runs inside the revision transaction, a
block rolls the revision, hit counter and same-transaction log rows back. That is
the intentional trade-off: a blocked attempt is reported through the exception,
not persisted as a separate committed log row. Queued tags from an aborted
transaction are discarded at the start of the next revision on that page.

Browser warning messages are carried by a `ContextVar` collector
(`collect_abuse_warnings()`), so the service API and typed-hook payload stay
unchanged. When no collector is active, such as through the REST API, warnings
are not displayed; the definition's hit count still records the match.

## Browser UI

| Route | View | Permission |
| --- | --- | --- |
| `/special/abuse-filter/` | `apps.abuse.views.abuse_filter_view` | `core.edit_interface` for listing and every mutation |
| `/special/abuse-filter/log/` | `apps.abuse.views.abuse_filter_log_view` | `core.read`; hidden rows need `core.suppress_page` or superuser |

The definition page shows the rule, actions, enabled state, hit count and update
time, and exposes an edit link plus enable/disable controls. The log page can be
narrowed by filter and, for suppression holders, by hidden state. Both are linked
from the special-page index.

## Services

| Module | Public functions |
| --- | --- |
| `rules.py` | `compile_rule`, `CompiledRule`, `RuleContext`, field/limit constants |
| `services/filters.py` | `create_abuse_filter`, `update_abuse_filter`, `set_abuse_filter_enabled`, `get_abuse_filter`, `parse_actions`, `filter_cache`, signal invalidators |
| `services/evaluation.py` | `evaluate_revision_before_create`, `apply_revision_after_create`, `build_rule_context`, `changed_text`, `enabled_filters` |
| `context.py` | `collect_abuse_warnings`, `add_warning`, `queue_tags`, `discard_tags`, `take_tags`, `clear_abuse_context` |
| `views.py` | Browser definition and log views |

Every write service calls `require(actor, "edit_interface")` and wraps its writes
in `transaction.atomic()`; the view repeats the permission check for an early
rejection.

## Limitations

- No REST endpoint or MediaWiki `AbuseFilter` API surface yet; the browser UI and
  services are the supported entry points.
- There is no throttle, `disallow`, range-block or per-filter test console.
- Blocked attempts are not persisted as log rows because the veto rolls back the
  revision transaction.
- Regular expressions are trusted administrator input, not a sandbox against a
  malicious administrator. The language prevents code execution, not every
  pathological pattern.
