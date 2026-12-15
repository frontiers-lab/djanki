# Design tokens

Every value the interface is allowed to use. Tokens live in `@layer tokens` at the top
of `apps/webui/static/webui/djanki.css`; a component that needs a colour, size,
duration or stacking order reaches for one of these instead of inventing a value.

Light values are declared on `:root`. Dark mode redefines **roles only** under
`prefers-color-scheme: dark`, so a component never needs a dark branch. `color-mix()`
borders resolve per mode on their own. Print redefines the paper/ink/rule roles and
hides chrome; it does not add component rules.

## Colour

### Surfaces and text

| Token | Light | Dark | Role |
| --- | --- | --- | --- |
| `--paper` | `#eceee8` | `#121411` | Page background. A pale sage-grey stock, deliberately not cream. |
| `--surface` | `#ffffff` | `#1a1d18` | Inputs, panels, menu, info panel. One step up from paper. |
| `--surface-2` | `#f3f4ef` | `#22261f` | Code, table headers, toolbar, hover fills. |
| `--surface-3` | `#e6e9df` | `#2c3128` | Stronger fills and pressed states. |
| `--ink` | `#191c18` | `#e8ebe2` | Body text and headings. Green-black, not neutral black. |
| `--ink-2` | `#4b5249` | `#b0b7aa` | Secondary text: subtitles, labels, notices. |
| `--ink-3` | `#646c5f` | `#8c9487` | Tertiary: column headers, timestamps, hints. AA on every surface. |
| `--rule` | `#dde0d4` | `#2c3129` | Hairlines between rows and sections. |
| `--rule-2` | `#bcc3ae` | `#3c4238` | Stronger rules: input borders, table headers, panel borders. |
| `--selection` | `#d5deee` | `#2f3a4a` | Text selection. |
| `--row-hover` | `color-mix(in srgb, var(--ink) 3.5%, transparent)` | `6%` | Table row hover. |

### Interactive and semantic

| Token | Light | Dark | Role |
| --- | --- | --- | --- |
| `--link` | `#1d4e9e` | `#a9c0f5` | Links, focus ring and the primary action. |
| `--brand` | `#1d4e9e` | `#9db6f2` | Filled primary actions, active navigation, the mark. |
| `--brand-ink` | `#ffffff` | `#101a33` | Text on a filled brand surface. |
| `--brand-wash` | `#e8eef9` | `#1e2740` | Active navigation, selected choices, brand chips. |
| `--link-visited` | `#5b3f86` | `#c7afe0` | Visited links. |
| `--link-hover` | `#12315f` | `#cdd9f8` | Hovered links. |
| `--attention` | `#8a5310` | `#dea95e` | Locks, pending proposals, old revisions, warnings. |
| `--attention-wash` | `#f6ecda` | `#2a2318` | Background for attention chips and notices. |
| `--attention-border` | `color-mix(in srgb, var(--attention) 45%, transparent)` | same | Attention chip/button border. Notices keep a solid leading rule. |
| `--danger` | `#8b2f2a` | `#e4918b` | Conflicts, deletions, missing pages, errors. |
| `--danger-wash` | `#f8e7e4` | `#2b1a19` | Background for danger chips, notices and deleted diff lines. |
| `--danger-border` | `color-mix(in srgb, var(--danger) 40%, transparent)` | same | Danger chip/button border. |
| `--success` | `#2c6a4a` | `#86c3a2` | Clean merges, diff additions, confirmations. |
| `--success-wash` | `#e5f0e9` | `#17241d` | Background for success chips and notices. |
| `--success-border` | `color-mix(in srgb, var(--success) 40%, transparent)` | same | Success chip/button border. |

### Measured contrast

Ratios are against the surfaces that role is actually used on: `--paper`, `--surface`,
`--surface-2`, `--surface-3`, and the three washes. All text roles clear WCAG AA (4.5:1) on
every one of them, in both schemes. The full matrix is in
[accessibility.md](accessibility.md).

| Role | Light range | Dark range |
| --- | --- | --- |
| `--ink` | 14.22–16.40 | 12.68–15.36 |
| `--ink-2` | 5.81–6.70 | 6.93–8.40 |
| `--ink-3` | 4.71–5.43 | 4.80–5.81 |
| `--link` | 8.42–9.72 | 8.13–9.85 |
| `--link-visited` | 7.41–8.55 | 7.38–8.94 |
| `--attention` | 5.28–6.08 | 7.35–8.91 |
| `--danger` | 6.91–7.97 | 6.45–7.81 |
| `--success` | 5.37–6.19 | 7.65–9.27 |

Rules are structural, not text: they are drawn at 1px and are not required to meet a
text ratio. Focus is carried by `--link` and the 2px outline, not by colour alone.

## Type

Two scales, deliberately separate. The UI/display scale sizes chrome and titles; the
prose scale sizes headings inside article text. Do not use one for the other.

| Token | Size | Role |
| --- | --- | --- |
| `--text-xs` | `0.75rem` (12px) | Labels, timestamps, chips, table headers. Nothing is set below this. |
| `--text-sm` | `0.8125rem` (13px) | UI text, table cells, metadata. |
| `--text-ui` | `0.9375rem` (15px) | Default body/UI size. |
| `--text-body` | `1.0625rem` (17px) | Prose. |
| `--text-h3` | `1.25rem` (20px) | Section titles in app pages. |
| `--text-h2` | `1.5rem` (24px) | Page-level secondary headings. |
| `--text-h1` | `clamp(1.9rem, 1.5rem + 1.6vw, 2.5rem)` | Page title. Fluid between 30px and 40px. |
| `--prose-h1` | `1.5rem` | `h1` inside article prose. |
| `--prose-h2` | `1.35rem` | `h2` inside article prose. |
| `--prose-h3` | `1.15rem` | `h3` inside article prose. |
| `--prose-h4` | `1rem` | `h4`–`h6` inside article prose. |

| Token | Value | Role |
| --- | --- | --- |
| `--lh-prose` | `1.72` | Prose leading. A serif at a 72ch measure needs the room. |
| `--lh-ui` | `1.5` | UI leading. |
| `--lh-tight` | `1.2` | Display headings. |
| `--measure` / `--reading` | `72ch` | Reading measure. |
| `--shell` | `86rem` | Maximum page frame. |
| `--sidebar` | `14rem` | Navigation column at ≥64rem. |
| `--outline` | `14rem` | Outline margin at ≥75rem. |

Families:

| Token | Stack | Role |
| --- | --- | --- |
| `--font-prose` | `Literata`, `Songti SC`, `Source Han Serif SC`, `Noto Serif SC`, `Iowan Old Style`, Palatino, Georgia, serif | Article text and titles. Literata is self-hosted (OFL, latin + latin-ext). |
| `--font-ui` | `Schibsted Grotesk`, `PingFang SC`, `Hiragino Sans GB`, `Source Han Sans SC`, `Noto Sans SC`, `-apple-system`, `Segoe UI`, sans-serif | Chrome, forms, tables. Self-hosted (OFL). |
| `--font-mono` | `ui-monospace`, `SF Mono`, `JetBrains Mono`, Menlo, Consolas, monospace | Source editor, diff, checksums. |

Chinese text falls through to a CJK stack that matches the role: a serif CJK face next
to a serif Latin one, a sans CJK face next to Schibsted. CJK faces are system fonts,
not self-hosted; a full subset would dwarf the page. Numerals in tables, counts and
timestamps use `font-variant-numeric: tabular-nums` so columns line up.

## Space

A 4px scale, with a 2px step for dense lists and hairline separations.

| Token | Value | Use |
| --- | --- | --- |
| `--s0` | `0.125rem` (2px) | Navigation-tree gaps, outline gaps, dense list rhythm. |
| `--s1` | `0.25rem` | Tight inline gaps. |
| `--s2` | `0.5rem` | Control gaps, running-head padding. |
| `--s3` | `0.75rem` | Cell padding, form gaps. |
| `--s4` | `1rem` | Standard block spacing. |
| `--s5` | `1.5rem` | Section spacing. |
| `--s6` | `2rem` | Large section spacing. |
| `--s7` | `3rem` | Page-level separation. |
| `--s8` | `4.5rem` | Main bottom padding. |

## Controls, radii, containers

| Token | Value | Use |
| --- | --- | --- |
| `--control-h` | `2.5rem` (40px) | Buttons, inputs, selects, search and menu summaries. |
| `--control-h-sm` | `2rem` (32px) | Small buttons and footer controls. |
| `--control-pad-x` | `0.85rem` | Default button inline padding. |
| `--input-pad-y` / `--input-pad-x` | `0.55rem` / `0.7rem` | Input/select/textarea geometry. |
| `--r-xs` / `--r-sm` | `4px` / `6px` | Code and small marks / controls and inputs. |
| `--r-md` / `--r-lg` | `10px` / `16px` | Cards and menus / the auth card. |
| `--header-h` | `3.75rem` (60px; 3.5rem below 64rem) | Sticky header height. |
| `--sidebar` | `14rem` | Navigation column at ≥64rem. |
| `--outline` | `14rem` | Outline margin at ≥75rem. |
| `--s7` | `3rem` | Gap between the reading column and the outline. |
| `--editor-min-h` | `32rem` (24rem on phones) | Source textarea working height. |
| `--shadow-menu` | `0 14px 32px rgb(20 26 20 / 14%)` | Menus and the mobile drawer. |
| `--shadow-card` | `0 1px 2px rgb(20 26 20 / 5%)` | The card's barely-there lift. |

The info disclosure's circular trigger is the one exception to the radius scale: a
circle is the form the glyph needs, not a third radius.

## Motion, focus, stacking

| Token | Value | Use |
| --- | --- | --- |
| `--duration` | `120ms` | The single interaction duration. |
| `--ease` | `cubic-bezier(0.2, 0, 0.2, 1)` | The single easing curve. |
| `--focus` | `2px solid var(--link)` | Focus outline. |
| `--focus-offset` | `2px` | Focus outline offset. |
| `--z-header` | `20` | Sticky header and info panel. |
| `--z-skip` | `100` | Skip link, above everything. |

There is no page-load animation and no scroll-triggered reveal. Only colour and border
change on interaction, plus the skip link entering view. `prefers-reduced-motion:
reduce` collapses durations.

## Dark mode

Dark mode follows `prefers-color-scheme`. There is no in-page toggle and no stored
preference. Only the colour roles above change; typography, spacing, radii, control
heights, motion and stacking are identical in both schemes. A component must never
contain a dark-mode branch of its own.

## Print

Print redefines `--paper` to white, `--ink` to black, `--ink-2` to `#333` and `--rule`
to `#ccc`. It hides the header, outline margin, outline disclosure, action row, pager
and skip link, and sets body/prose to 11pt. Links print black and underlined. A
reference work is meant to be printable; the print path is part of the system, not an
afterthought.
