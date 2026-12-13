# 0027 — Scribunto libraries, CPU budget and tracking categories

- Status: Accepted
- Date: 2026-12-13

## Context

ADR 0025 introduced the Lua sandbox, `mw.text`, `mw.ustring`, `mw.title`,
`mw.log`, part of `mw.site`, parser functions and category sort keys. It recorded
three gaps that make real Scribunto modules fail or hold requests open:

- There was no wall-clock budget. A module such as `while true do end` was only
  stopped after five million instructions, which can still spend seconds of CPU on
  a request, and the stub `mw.site.stats` was absent.
- `mw.language` was absent, so modules could not format numbers, choose plural
  forms, inspect directionality or case-fold the first letter through the API
  real modules use.
- Script failures and template loops were logged but invisible to editors. There
  was no tracking category, so nobody could find pages that needed fixing.

`mw.html` was also requested. The renderer escapes all non-generated markup and
render-v1 has no raw-HTML channel. Adding one would require a sanitizer, a render-v2
contract and matching Rust output; that is a separate project, not a library subset.

## Decision

1. **Wall-clock budget.** `_ExpansionBudget` carries an absolute
   `time.monotonic()` deadline alongside the instruction, expansion-count and size
   caps. It is checked in every expansion loop, template transclusion, parser
   function and module invocation. The Lua runtime receives the same deadline and
   a debug hook calls back every 1000 instructions. The hook is a Lua closure but it
   calls a Python callback held as a captured upvalue; the callback owns the
   instruction counter and deadline and raises a dedicated exception, so module code
   cannot disable the guard by reassigning `error` or a Lua-visible deadline flag.
   `error`, `select`, `table.unpack`, `pcall` and `xpcall` are captured as locals
   before any module runs, and the `pcall`/`xpcall` wrappers re-raise when Python
   reports the abort, so a caught hook error cannot keep the module looping. A CPU
   or instruction abort fails the whole expansion closed to empty text and logs one
   warning. The budget is configured by `DJANKI_TEMPLATE_CPU_SECONDS` (default 2
   seconds; `<= 0` disables the wall-clock cap while the instruction cap remains).
2. **`mw.language` subset.** `getContentLanguage()`, `new(code)`/`getLanguage(code)`,
   `isRTL(code)`, `getDir(code)`, `formatNum(value, nocommafy)`, `plural(n, ...)`
   and `ucfirst`/`lcfirst` are exposed on both the module table and language
   objects (`:isRTL()`, `:formatNum()`, and so on). The content language comes from
   `settings.LANGUAGE_CODE`. The table and objects are built by a pure-Lua prelude;
   Python helpers implement RTL detection, comma grouping, casing and plural rules.
   `formatNum` only converts finite Lua numbers: strings and other values pass
   through unchanged, and values past a decimal-exponent, integer-size or output
   length bound fall back to their plain string form, so a huge numeric string
   cannot drive unbounded `Decimal` → `int` → `str` work inside the non-interruptible
   Python callback. English uses `n == 1` → first form, else second; `zh` and other
   one-form languages always use the first form.
3. **`mw.site.stats`.** The runtime receives a request/page-scoped stats mapping
   with `pages`, `articles` (main namespace, live, unsuppressed, non-redirect),
   `edits`, `files` and `users`. The budget computes it once per page expansion
   with aggregate-only queries and caches it for every module on that page. When
   expansion happens inside a write transaction (tracking is computed before the
   revision is created), the counts include that transaction's uncommitted rows and
   are a best-effort snapshot, not a consistent read view. The queries stay
   aggregate-only so a render never materializes page rows.
4. **`expand_templates_with_tracking()`.** It returns a `TemplateExpansion`
   (`text`, `tracking_categories`); `expand_templates()` is the text-only wrapper
   used by existing renderers. Cycles and the nesting limit mark
   `Pages with template loops`; Lua errors, a missing `lupa` runtime and CPU or
   instruction aborts mark `Pages with script errors`. Categories live in a set, so
   repeated failures cannot duplicate them. Exhausting the expansion-count or size
   cap is a legitimate large page, not an error: those paths return the accumulated
   text plus the raw remaining wikitext, matching the size-cap fallback, and do not
   blank the page or add a tracking category.
5. **Server-managed properties.** A revision-time properties enricher registered
   by the template app recomputes `properties.tracking_categories` from the new
   main text and runs before the revision is created. Client input is stripped of
   this key by `validate_properties`, so editors cannot forge or remove it. A
   main-text edit recomputes the key even when the editor did not submit the
   properties slot; a properties-only edit preserves the current key. A page that
   stops erroring therefore loses its tracking category on its next revision.
6. **Category projection and hidden set.** `sync_category_bindings` merges
   `properties.tracking_categories` with ordinary categories and records
   `CategoryBinding.is_tracking`; rebuilds compare and repair the flag. Tracking
   categories are real memberships, so their category pages can list affected
   pages, but the built-in normalized hidden set hides them from page footers and
   from MediaWiki `prop=categories` for ordinary readers independent of whether a
   category page exists. Suppression reviewers receive them by default and other
   callers can request them with `clshow=hidden`; rows carry `"hidden": ""`.
7. **`mw.html` deferred.** It is not implemented in this decision. A raw-HTML
   channel needs a sanitizer, a new render contract and Rust parity; exposing
   unsanitized module output would break the escaping guarantee that the current
   renderer relies on.

## Consequences

- Runaway Lua now has a bounded wall-clock cost per page render, and the
  instruction cap still catches tight loops that finish inside the deadline.
- Modules written against the common `mw.language` and `mw.site.stats` surface
  work, but this remains a documented subset: no full CLDR plural rules, no digit
  localization, and no language conversion.
- Tracking categories make template and module failures discoverable without
  changing the main content or requiring an editor to add a category manually.
- Tracking membership is derived at revision save time. Pages written before this
  decision acquire it on their next main-text edit; `rebuild_category_bindings`
  only reconciles bindings from the properties already stored in each revision.
- The hidden set is built in, not driven by a wiki page, so a tracking category
  cannot be un-hidden by editing its category page.
- `mw.html` remains unavailable; modules that return HTML-shaped wikitext still
  get escaped output.

## Rejected alternatives

- **Only raise the instruction cap.** Instruction count is not time: a slow
  operation or a host under load can exceed the request budget long before the
  count is reached.
- **Kill the runtime from a separate thread.** Lupa does not offer a safe
  cross-thread abort, and the Python GIL makes a timer thread unable to interrupt
  the running Lua state reliably. A hook callback is cooperative but works for the
  documented sandbox.
- **Store tracking categories only on `CategoryBinding`.** Properties are the
  single write source for category membership (ADR 0010/0022); writing bindings
  directly would create a second source of truth and break rebuilds.
- **Show tracking categories like ordinary hidden categories.** `__HIDDENCAT__`
  depends on a category page existing and being editable. Tracking must be hidden
  even when no page exists and cannot be disabled by editors.
- **Ship `mw.html` with escaping disabled.** It would turn every Module editor into
  an XSS vector and contradict render-v1.
