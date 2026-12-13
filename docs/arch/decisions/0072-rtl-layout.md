# ADR 0072 — Right-to-left layout direction

- **Status:** Accepted
- **Date:** 2026-12-14
- **Depends on:** [ADR 0019](0019-mediawiki-namespace-interface-messages.md),
  [ADR 0023](0023-interface-redesign.md),
  [ADR 0033](0033-chinese-variant-conversion.md)

## Context

The web interface shipped with a left-to-right shell. Its stylesheet already
uses logical properties (`margin-inline`, `padding-inline`, `inset-inline`,
`border-inline`, `text-align: start/end`) for most layout, so the header, body
grid, sidebar, margin outline and dropdown panels would mirror if the document
declared `dir="rtl"`. What was missing was a direction value on `<html>`, a
reader preference, and rules for the few physical values and directional icons
that cannot mirror by themselves.

The site advertises English and eight Chinese options in `settings.LANGUAGES`.
Both Chinese catalogues read left-to-right, and the repository has no Arabic,
Hebrew, Persian or other RTL catalogue. Adding an RTL code to `LANGUAGES` today
would advertise a language whose interface text silently falls back to English.
Text direction and translation coverage therefore have to be separate decisions.

## Decision

### One resolver, one attribute

`common/text_direction.py` owns the direction vocabulary:

- `RTL_LANGUAGE_CODES` is the canonical set of right-to-left primary language
  subtags. `apps/template/services/lua.py` reuses it for
  `mw.language.isRTL`/`getDir`, so Scribunto modules and the browser agree.
- `normalize_direction()` accepts `ltr`, `rtl`, and an empty/automatic value.
- `direction_for_language()` looks only at the primary subtag, so `ar-EG` and
  `he_IL` are RTL.
- `direction_for_request()` resolves, in order: the `?text_direction=` preview
  parameter, the session key `_text_direction`, then the active interface
  language (already resolved by `LocaleMiddleware` from the language cookie and
  `Accept-Language`). The active language is the same value used for `<html
  lang>`, so the two attributes cannot disagree.

`apps.webui.context_processors.page_meta` exposes the resolved value as
`text_direction`, and `base.html` renders:

```html
<html lang="{{ page_language|default:CURRENT_LANGUAGE }}" dir="{{ text_direction|default:'ltr' }}">
```

The fragment shell (`_fragment.html`) does not render an `<html>` element; the
direction is established by the full document and survives a History API swap.

### The reader preference

`UserPreferences` stores typed columns rather than a JSON blob, so direction is
a column too:

```python
text_direction = models.CharField(max_length=8, blank=True, default="")
```

The empty value means "follow the interface language"; `ltr` and `rtl` are
explicit overrides. `apps.user.services.preferences.update_preferences()`
validates the value and raises `InvalidPreferences` for anything else. Migration
`user.0018_userpreferences_text_direction` adds the column and depends on
`0015_watch_expires_at`, the latest migration in this branch.

The profile section of `/preferences/` renders a three-option select. Like
`language` and `timezone`, the value is copied to the session as
`_text_direction` on profile save and by the `user_logged_in` signal, so the
render path does not issue a preference query per request.

The new control labels use `gettext_lazy` rather than `ui_lazy` and the template
does not add a `{% ui %}` key. The interface-message registry and `locale/**`
are maintained separately; this feature does not regenerate them, so an English
fallback is correct until the catalogues catch up.

### Preview without claiming a language

No RTL language is added to `settings.LANGUAGES`. A reviewer can add
`?text_direction=rtl` (or `ltr`) to any URL to see the mirrored shell; the
parameter is not stored. A signed-in reader can make the choice permanent in
Preferences. A site that later ships a translated RTL catalogue only needs to
add its code to `LANGUAGES`; the direction helpers already recognise it and no
template or CSS change is required. The query parameter and the preference both
affect layout only, never the active gettext catalogue.

### Stylesheet

The base layout keeps its logical properties. A scoped block adds:

- `[dir="rtl"] .search__input` physical padding swap (the icon and submit button
  sit at opposite inline ends), with a phone-width variant;
- `[dir="rtl"] .prose blockquote` corner swap for the inline-start rule;
- `[dir="rtl"] .icon--directional { transform: scaleX(-1) }`, enabled by the
  `{% icon %}` tag for arrows, exit, undo, external-link, list and random-page
  symbols;
- `direction: ltr` for source textareas, the syntax overlay, prose code and the
  diff, because markup and code are left-to-right regardless of the chrome;
- `direction: ltr` for email, URL and telephone inputs;
- explicit start/end alignment for tables;
- print rules that keep reading text RTL while source blocks stay LTR.

Every rule is scoped to `[dir="rtl"]`, so a left-to-right document renders
exactly as before. The shell's existing logical properties do the rest: the
sidebar moves to the right, the header actions and dropdown panels swap sides,
and the margin outline changes columns without a directional rule.

## Consequences

- A reader can choose a direction, and an RTL interface language works as soon
  as its catalogue exists. The direction does not depend on a CSS framework,
  JavaScript or a new dependency.
- The preference adds one column and one migration. It is copied to the session
  like the existing language and timezone values, so the per-request cost is
  unchanged.
- RTL language support is honest: the site never advertises a language whose
  interface is untranslated. The preview parameter is a development and review
  aid, not a way to ship an unreviewed translation.
- Directional icons are identified at render time. Adding a new directional
  symbol to `_icons.html` also requires adding its name to `DIRECTIONAL_ICONS`.
- The editor remains usable: source text is LTR, and the highlighter overlay
  shares that direction, so the overlay and textarea stay aligned.

## Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Add `ar`, `he` and `fa` to `LANGUAGES` immediately | Their gettext catalogues do not exist; readers would see English chrome under an RTL layout, which is an untranslated language claim. |
| Derive direction from the page content language | The interface language is the shell's language; a page may contain mixed scripts and must not re-layout the chrome. |
| Store direction in a JSON preferences blob | `UserPreferences` is deliberately typed; a JSON field would need a migration anyway and lose validation. |
| Mirror the whole stylesheet with a build transform | The shell already uses logical properties; a transform would make the source harder to read and risks changing LTR output. |
| Flip every icon automatically | Search, user, close, theme and chevron icons are direction-neutral; mirroring them would look broken. |
| Read the preference from the database on every request | The session already carries language and timezone; reusing it keeps the query budget unchanged. |

## Follow-up work

- Add a translated RTL catalogue and its code to `LANGUAGES`; the direction
  resolver needs no change.
- Audit future components for physical properties and use logical equivalents
  or a scoped `[dir="rtl"]` rule.
- Consider a sticky anonymous preview once a reader-facing RTL catalogue ships;
  the current query parameter is intentionally per-response.
