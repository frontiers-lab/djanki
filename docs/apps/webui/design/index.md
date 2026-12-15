# Web UI design

The browser interface for Djanki: what it is for, what it looks like, and why each
part of it exists. The stylesheet is `apps/webui/static/webui/djanki.css`, the
behaviour is `apps/webui/static/webui/djanki.js`, and the shell is
`apps/webui/templates/webui/base.html`.

This page is the entry point to the design system. The reference lives in Markdown;
there is no `/special/design/` page and no component gallery in the application.

| Document | What it answers |
| --- | --- |
| [tokens.md](tokens.md) | Every colour, type step, space step, radius, control height, duration, z-index, shadow and focus token, with measured contrast. |
| [components.md](components.md) | Each component's purpose, class API, markup skeleton, states and copy rules. |
| [accessibility.md](accessibility.md) | Targets, the measured contrast matrix, focus, keyboard, motion, hit targets and error states. |
| [contributing.md](contributing.md) | How to add or change a token, component or utility without breaking the system. |

## What the interface is for

Djanki is a wiki. Its readers arrive with one of three jobs:

1. **Read a page.** Usually a page someone linked them to, or one they searched for.
2. **Find a page.** Search, recent changes, a category, a watchlist.
3. **Change a page.** Edit the text, review a paragraph, argue with the history.

Everything else in the interface exists to keep those three jobs unblocked. A design
that adds a fourth job — browsing a dashboard, admiring a hero, exploring a menu —
has taken attention away from the three.

The interface ships in English and Simplified Chinese. The footer carries a small
language switch because a reader should not have to sign in to read the chrome in
their language; signed-in readers also have the same choice in Preferences, which
wins for their account. `Djanki:` messages resolve in the active language, with
per-language subpages kept as an advanced capability. (`MediaWiki:` remains an
accepted alias for imported titles.)

The site root is not a separate homepage. `/` redirects to the wiki's main page; the
title comes from `Djanki:Mainpage` (default "Main Page"), so the home is an
ordinary document with a title, history and edit actions.

## The thesis: a document with a living margin

A wiki's material is *text and its lineage*. Djanki goes further than MediaWiki: the
paragraph, not the page, is addressable (`ParagraphLock`, `MergeProposal`). The
interface says so in two places and nowhere else:

- the **running head** above the title, which states who last saved the page, when,
  and how many times it has been saved;
- the **margin**, which carries the page's outline and, in future, site-defined
  navigation.

Every surface — reading page, editor, list, settings form — sits on the same
raised sheet (`.main`: surface, hairline border, large radius, card shadow)
inside the shell, so cards and tables inside it read as structure rather than
objects floating in an empty field (ADR 0077). The prose column stays plain. There are no cards around paragraphs, no badges over
text, no icon gutter. The one place where the page's own structure is visible is the
margin — which is where a printed page has always kept it.

## What we took from the Human Interface Guidelines, and what we left

The HIG mirror at `hig/` was read as a set of arguments about interfaces, not as a
platform to imitate. Apple-specific material is excluded.

| Taken | Why it transferred |
| --- | --- |
| Clarity, deference, depth | The hierarchy argument: content is foreground, chrome is background. Chrome here is a hairline, not a shadow. |
| Semantic colour | Colour means something (link, attention, danger, success), never "brand accent applied to a card". Both palettes are defined by role, so dark mode redefines roles instead of repainting hexes. |
| Dynamic Type → fluid scale | `clamp()` on the display size and a fixed rem scale below it. Text grows with the reader's default size, and nothing is set below 12px. |
| Minimum hit targets | Buttons, inputs, selects and menu controls are ≥40px tall; small footer controls are ≥32px. Inline and navigation links are exempt but clear 24px. |
| Feedback and empty states | Every list has an empty state that names the situation and offers the next action. Errors say what happened and what to do. |
| Writing guidance | Active voice, sentence case, one action name through the whole flow, no apologising error copy. |
| Accessibility | Visible focus ring, skip link, live-region announcements, no colour-only encoding, reduced-motion support. |
| Dark Mode | Follows the system until the reader chooses; the header toggle remembers the choice in `localStorage`. |
| Layout: margins, measure, safe rhythm | The measure is held at 72 characters; the page frame is capped; the margin is a working column, not padding. |

| Left | Why |
| --- | --- |
| SF / SF Symbols / Dynamic Type implementation | Fonts: **Literata** (reading) and **Schibsted Grotesk** (chrome), both OFL and self-hosted variable fonts, declared with `@font-face` at the top of the stylesheet (Latin + Latin-ext subsets, `font-display: swap`); CJK falls through to system serif/sans. Icons: one inline SVG sprite in `webui/_icons.html`, referenced by `{% icon %}`; icons support words and need no font or CDN. |
| Liquid Glass and Materials | No translucency, no blur, no vibrancy. A reference work is read for a long time; frosted layers cost legibility and buy nothing. |
| App-icon, sheet, tab-bar, haptic, watchOS/visionOS patterns | Platform idioms for apps, not for a hypertext site. |
| The system colour palette | Djanki is not an Apple app; using Apple's blues would read as imitation rather than decision. |

## Tokens, in one paragraph, with the details elsewhere

Paper is a pale sage-grey (`--paper`), deliberately not cream, because it reads as
stock rather than parchment. Ink is a green-black, and the three ink roles carry a
hierarchy that stays above AA on every surface. Links are indigo because a wiki link
is a reference, not a brand. Attention, danger and success are semantic roles with a
wash for each; dark mode redefines the roles and leaves the component rules alone.

The complete values, contrast measurements and the two type scales (UI/display and
prose) are in [tokens.md](tokens.md). The short version: radii are 6px on controls and
10px on cards and panels; spacing is a 4px scale with a 2px step for dense lists; there is one
interaction duration; and no component invents a colour, height, radius or z-index
outside the token layer.

## Layout

### Desktop, wide (≥ 64rem)

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ D Djanki   ⌕ Search pages…        [＋ Create page]  ◐  [Ruping ▾]           │ 60px, sticky
├──────────────────┬───────────────────────────────────────────────────────────┤
│ 探索              │  Kassel                                       [Edit]   │ title
│  首页             │  Last edited 2026-12-07 · By Ruping · 128 revisions   │ running head
│  随机页面         │  ───────────────────────────────────────────────────  │
│  最近更改         │  Read   Edit   History              ☆ Watch   ⋯ More  │ tabs
│  搜索             │                                                       │
│ 参与              │  Kassel is a city in Hesse, Germany. It is the …      │ 72ch prose
│  新建页面         │                                                       │
│  上传文件         │  ## History                                           │ outline
│ 我的              │  The city was first mentioned in 913 …                │ in margin
│  监视列表         │                                                       │
│  我的贡献         │                                                       │
│  偏好设置         │                                                       │
│ 工具              │                                                       │
│  特殊页面         │                                                       │
├──────────────────┴───────────────────────────────────────────────────────────┤
│ Djanki · GPL-3.0 · 特殊页面 · 最近更改           语言 [简体中文 ▾] [应用]   │
└──────────────────────────────────────────────────────────────────────────────┘
   14rem sidebar          72ch measure                     14rem outline
```

The header holds the three global tools every wiki reader expects: a search field
that expands to the available width, a primary "Create page" action, and the account
menu. The theme button sits beside the account menu. The left column groups
navigation into Explore, Contribute, Mine and Tools; the same partial renders into
the mobile drawer, so a reader learns one map.

### Tablet (64rem–75rem)

The sidebar becomes the header drawer. The reading column keeps its measure; the
outline moves into the "On this page" disclosure above the article while the
72ch reading measure stays intact.

### Phone (< 48rem)

```
┌──────────────────────────┐
│ D  ＋  ◐  Ⓤ  ≡           │
│ ⌕ Search pages     [⌕]   │
├──────────────────────────┤
│ Kassel                   │
│ Last edited … · By …     │
│ Read Edit History ☆ ⋯    │  horizontally scrollable tab row
│ prose …                  │
└──────────────────────────┘
```

Breakpoints and what changes at each:

| Width | Change | Why |
| --- | --- | --- |
| 48rem | header wraps to two rows; search becomes full width; secondary tab labels become icons | a search field and a brand do not fit on one line |
| 64rem | the sidebar becomes a drawer | below this the navigation column would crowd the reading measure |
| 75rem | the outline moves back into the right margin | below this a 14rem column would eat the measure |

Alignment: reading text starts at the inline start — left in a left-to-right
document, right when `<html dir="rtl">`. Utility pages use a wider 72rem column
because tables and filters need horizontal room; the prose measure never widens.

## Components, and why each one exists

Every component below answers a question a reader actually has. If it does not, it is
not in the interface. The class API, markup and states are in
[components.md](components.md).

| Component | Why it exists | Why here | Without it |
| --- | --- | --- | --- |
| **App header** | Answers "where am I, and what else is here" in one line, on every page. | Sticky, with the global search, the create action, the theme button and the account menu. | Search and account management become destinations. |
| **Brand** | Returns to a stable home. A wiki has no other root. | Top-left, the conventional origin. | Readers cannot get home from the middle of an article. |
| **Search field in the chrome** | A wiki is navigated by retrieval, not by a tree. | Header: finding a page never costs a page load; the `/search/` page reuses the same field instead of drawing a second one. | Search becomes a destination rather than a reflex. |
| **Account slot** | Signing in is what puts a name on a save. | Right of the search field, lowest prominence — most readers are anonymous. | Readers cannot tell whether their edits will be attributed. |
| **Navigation drawer** | Carries the same grouped navigation below the sidebar breakpoint. | Header, only when the sidebar is not shown; a `<details>` element so it works without JavaScript. | Narrow viewports lose every destination except search. |
| **Sidebar / nav groups** | The site's persistent destinations, in one place, grouped by intent. | A left column at ≥64rem; the same partial rendered into the drawer below that. | Navigation would live only in a dropdown, invisible until opened. |
| **Running head** | A reader needs provenance before trusting text: last save, who, how many revisions. | Directly above the title, as a labelled strip divided by hairlines. It is the page's colophon. | Freshness and authorship are hidden on a separate history page. |
| **Page title** | The page's identity; aliases 301 to it. | The largest type on the page, once. | — |
| **Page tabs** | The conventional wiki actions: Read, Edit, History. | Under the title; Watch and a "More" menu (Properties, Move, Paragraph review, Page information) sit at the trailing edge. | Actions would be scattered between a menu and a footer. |
| **Primary button** | Editing and creating are the wiki's core gestures. | The filled "Create page" in the header and the filled Edit action on a page. Everything else is a quiet button or a menu item. | Every action competes for attention; none reads as primary. |
| **Outline** | Long reference pages are unreadable without an index of their sections. | The right margin at ≥75rem (generated from real `h2`/`h3` headings, with a current-section marker); a `<details>` disclosure above the article below that. | Long pages have no entry points other than scrolling. |
| **Prose column** | The content is the product. | 72ch, Literata, 17px/1.72. | — |
| **Document footer** | The colophon: which revision this is, a permanent link, page information. | After the text, where a reader looks once finished. | No stable way to cite exactly what was read. |
| **List rows** | Pages, categories and search hits are homogeneous — a table of equals. | Rows inside one card: the card groups the list, not each item. | Either a wall of cards or an unreadable paragraph of links. |
| **Tables** (history, recent changes, special listings) | Revision facts are genuinely tabular: date, editor, summary, revision. | One table card, sticky header, row hover; below 48rem each row becomes a labelled card through `data-label`. | Scanning a sequence over time becomes guesswork, and mobile readers get horizontal scroll. |
| **Chips** | Mark a row's exceptional state (minor, bot, suppressed, locked, conflict). | Inline, after the text they qualify, never as a colour-only signal — each chip carries a word. | Exceptions are invisible, or encoded only in colour. |
| **Notices** | Explain a consequence before it happens: old revision, edit conflict, closed registration. | Above the content they qualify, with a 4px leading rule in the semantic colour. | Readers act without knowing the state of what they are editing. |
| **Info disclosure** | Optional detail that would otherwise become a permanent helper paragraph. | Behind a small `i` trigger next to the label it qualifies. | The detail is either always visible or missing. |
| **Forms** | The write path. | Cards group related fields; one column on phones, a two-column grid for genuinely paired values; actions at the card footer. | — |
| **Source textarea** | The source is markup; the face should show its structure. | Monospace, full measure, resizable. | Prose styling lies about the content being edited. |
| **Diff** | Shows what changed between two revisions. | Full-width lines coloured by kind, signs kept in the text so a copied diff is still a diff. | The reader compares two pages by eye. |
| **Facts list** (`<dl>`) | Metadata is term/definition pairs, not prose. | Two-column definition grid, collapsing to one column on phones. | Metadata becomes a paragraph nobody scans. |
| **Pager** | Lists are long. | Below the list, with position and two labelled directions; labels say "newer/older" for revisions and "previous/next" for results. | Readers cannot tell which direction is backwards. |
| **Empty states** | Emptiness is information, not an error. | Inside the region that would have held the list; each names the situation and offers the next action. | A blank page reads as a broken page. |
| **Paragraph disclosure** | A page can have dozens of paragraphs; only one is being edited. | `<details>` per paragraph on `/paragraphs/{title}`, with the first line as its summary. | The page becomes a wall of open textareas. |
| **Lock control** | Paragraph locks are exclusive and time-limited; the reader must see and act on that. | Beside the paragraph's own metadata, inside its disclosure. | Locks are invisible until a save fails. |
| **Proposal table** | A merge proposal is a set of per-paragraph decisions. | A table of paragraph, change, conflict, base, proposed, decision — with the decide form in its row. | Reviewing a merge means reading a wall of paragraphs. |

### Rules that keep the page quiet

- **One filled action per form.** Everything else is a quiet button, a text link, or a
  link button. A page with several independent forms may show one per form, but only
  the page's own primary action reads as the next step; repeated row-level saves of the
  same action may stay filled.
- **Prose stays plain; utility surfaces use cards.** Reading text is never boxed.
  Lists, forms, editors and metadata get one card each so a reader can see where a
  task begins and ends.
- **Icons support words, never replace them** — except in the compact header on
  phones, where the create, theme and menu controls keep an accessible name. The
  inline SVG sprite is the only icon mechanism; there is no icon font.
- **One semantic colour per state.** Chips and notices carry a word as well as a
  colour.
- **Sentence case everywhere.** Labels may be bold but are never set in tracked
  capitals.

### The copy rule

Do not add secondary labels, explanatory paragraphs, helper copy, descriptive
subtitles or redundant microcopy. Let layout, visual hierarchy, spacing and a clear
primary action explain the interface.

Default behaviour is **remove**. A sentence survives only if it does one of these:

- states a consequence or requirement the reader must know before acting (email
  confirmation, password rules, block expiry, deletion or suppression, move/swap);
- is feedback about what just happened (a success or error notice);
- is a label, table header, action name, pagination direction, count or timestamp;
- defines the scope of a table or listing in a way the title cannot.

Never remove form labels, accessible names, error messages, or warnings about
dangerous and irreversible actions. Optional detail that is genuinely useful goes
behind the info disclosure, not into an always-visible helper paragraph:

```html
<details class="info">
  <summary class="info__trigger">
    <span class="info__glyph" aria-hidden="true">i</span>
    <span class="visually-hidden">More information</span>
  </summary>
  <div class="info__panel">…</div>
</details>
```

The partial lives at `apps/webui/templates/webui/_info.html` and takes an `info_text`
context variable. It is a native disclosure, so it works without JavaScript, on touch,
and with a keyboard; it is not hover-only.

After removing copy, apply the first-time-user test: on each screen, a new reader can
tell where to click next and what will happen. If not, the missing consequence
statement stays (or moves into an info disclosure), rather than a tutorial paragraph.

## Motion

There is no page-load animation and no scroll-triggered reveal. The only transitions
are 120ms colour/border changes on interactive elements, and the skip link sliding into
view on focus. `prefers-reduced-motion: reduce` removes them.

## Progressive enhancement and History API navigation

The server renders every URL completely. `djanki.js` upgrades same-origin link clicks
into client-side transitions:

1. The click is intercepted only for same-origin, same-window, unmodified GET
   navigations. Downloads, external links, `target`s and in-page anchors are left alone.
2. The client fetches the target URL with `X-Djanki-Fragment: 1`.
3. `apps.webui.context_processors.fragment_base` sees that header and switches the page
   template to `webui/_fragment.html`, which renders the same `{% block content %}` plus
   the document title and path — no shell, no second view layer, no parallel route set.
4. The client replaces `#content`, sets `document.title`, pushes the final URL
   (following redirects, so aliases land on their canonical address), updates
   `aria-current`, moves focus to the new heading and announces the title to a live
   region. `popstate` replays the same fetch without pushing.

Failure is always the same: on any error, a non-HTML response, a cross-origin response,
or a missing fragment, the client performs a normal navigation to the URL. With
JavaScript disabled the site is an ordinary server-rendered wiki.

Forms are not intercepted. A POST ends in a redirect, and a redirect deserves a full
page load.

## Search engine metadata

Every page carries:

- a `<title>` and a `<meta name="description">` derived from the rendered article
  (`apps/webui/seo.py` strips markup and cuts at 160 characters);
- `<link rel="canonical">` built from the request path with the query string dropped —
  `?page=2` and `?diff=…` are views, not documents;
- Open Graph tags (`og:type=article` on pages, with `article:modified_time`);
- a schema.org `Article` block in `application/ld+json`, with `<` escaped;
- `<meta name="robots" content="noindex">` on search results, edit, history, revision,
  diff, watchlist, login and registration, because those are views of a document or
  private state rather than documents.

Because the content is server-rendered, a crawler needs no JavaScript to read a page:
the fragment layer is an optimisation for the browser, never the only rendering.

## Internationalization

Templates render interface text through `{% ui %}`, which layers the
MediaWiki-namespace overrides of `apps.interface` over the same gettext catalogues
described in [ADR 0019](../../../arch/decisions/0019-mediawiki-namespace-interface-messages.md).
The English source string remains the gettext msgid, and `ui_lazy` gives form labels
the same runtime resolution. `LANGUAGES` ships English plus eight Chinese options
(Simplified, Traditional and six regional variants); `locale/zh_Hans` and
`locale/zh_Hant` hold the messages with `nplurals=1` (Chinese has one plural form).
A regional Chinese code keeps its identity for content conversion while
`ChineseVariantMiddleware` activates the shared `zh_Hans`/`zh_Hant` catalogue. The
footer language switch (and the sign-in card) is a POST to `set_language` carrying
`next`, so the reader stays where they were; the same choice is available in
Preferences. Page prose, captions and `-{...}-` conversion rules are converted for
display, while link targets, attributes and stored revisions are not. Dates use the
unambiguous `Y-m-d H:i` shape so a localized month name never changes the reading
rhythm, and language-sensitive numerals use `tabular-nums`.

### Right-to-left layout

Direction is a property of the interface, not of page prose. The shell renders
`<html lang="…" dir="rtl">` when the active interface language is RTL or when a
reader chooses an override in Preferences. A `?text_direction=rtl` query
parameter previews the mirrored shell without changing the language catalogue.

The layout needs few directional rules because it is written with logical
properties: the sidebar moves to the right, the header actions swap ends, the
margin outline changes columns, and dropdown panels anchor to the opposite edge.
The exceptions are deliberate and scoped to `[dir="rtl"]`:

| Surface | Rule |
| --- | --- |
| Search field | The icon and submit button swap inline ends; the padding swap has a phone-width variant. |
| Blockquote | The 3px inline-start rule moves to the right, so the rounded corners swap. |
| Icons | Arrows, exit, undo, external-link, list and random symbols mirror through `icon--directional`; search, user, close, theme and chevron symbols do not. |
| Source and code | The source textarea, syntax overlay, prose `code`/`pre`, diff and URL/email/tel inputs stay left-to-right because their content is machine-readable. |
| Tables | Header and body cells align to the inline start; numeric cells align to the inline end. |
| Print | Reading text follows RTL; source blocks stay LTR. |

Every rule is scoped to `[dir="rtl"]`, so the existing left-to-right layout is
unchanged. No RTL language is advertised until its catalogue exists; adding the
code to `LANGUAGES` is then the only change needed.

## Extension seams

Two things a MediaWiki site customises on its own are designed into the shell rather
than bolted on later:

- **Interface text and site assets** (`Djanki:*`): `apps.interface` resolves
  message overrides from namespace 8, and `base.html` injects
  `Djanki:Common.css` and `Djanki:Common.js` into the `site_styles` and
  `site_scripts` blocks. `{% block head_extra %}` stays available for a future
  gadget registry. Editing the pages requires `core.edit_interface`.
- **Sidebar** (`Djanki:Sidebar`): navigation lives in `webui/_site_nav.html`, one
  partial rendered into both the desktop sidebar and the header menu. The page is
  parsed as a small MediaWiki-style grammar: `* Section` starts a group and
  `** Label|Target` (optionally `|Icon`) adds a link whose target is a page title,
  an `http(s)` or single-slash relative URL, or a known `Special:` page. A
  malformed line is skipped; a missing, empty or over-limit page falls back to the
  built-in groups. The containers, breakpoints, `site-nav__*` classes and
  `aria-current` styling do not change. Interface administrators get an "Edit
  sidebar" link to `/edit/Djanki:Sidebar`, and `Special:AllMessages` documents the
  syntax. See [ADR 0076](../../../arch/decisions/0076-editable-sidebar.md).

The sidebar slot is reserved in the responsive grid (14rem at ≥64rem, the header
drawer below), so adding entries or replacing the groups with site-defined sections
does not change the layout.

## Rejected on purpose

| Rejected | Why |
| --- | --- |
| A card around every list row | One card groups a list; a row is not its own object. |
| Gradient washes, glow, frosted layers | Decoration that competes with text. |
| A dark-first palette | A reference work is read for hours; the paper-like light theme is the default, and dark follows the system. |
| Theme setting buried only in the OS | A reader may want one site dark while the rest of the desktop stays light; the header offers the override. |
| A language switcher in the primary header | The footer carries it: discoverable at the end of the page, not competing with search and account controls. |
| A hero with a big statistic | A wiki's home is a page like any other; a metric hero is not its job. |
| ALL-CAPS eyebrows and tracked labels | They appear on generated pages regardless of subject; sentence case carries labels here. |
| Middle-dot metadata strings (`A · B · C`) | The running head uses labelled pairs and hairline dividers instead; a dot between two facts says nothing about where one ends. |
| An icon font or icon CDN | One inline SVG sprite, self-hosted, keeps icons offline and theme-aware. |
| Client-side-only rendering | It would break crawlers, no-JS readers, and the existing Django test suite, for a benefit the fragment layer already provides. |
| Infinite scroll | It breaks the back button, the pager's position signal, and citation of "page 2". |
| A floating action bar on phones | It covers the text being read. The Edit button sits under the title. |
| Always-visible helper paragraphs | They accumulate, restate the heading, and push the content down. Detail goes behind the info disclosure. |
