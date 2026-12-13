# 0047 — Editor assistance and a dependency-free media viewer

- Status: Accepted
- Date: 2026-12-13
- Spec: Workstream (browser editing experience and MultimediaViewer equivalent)

## Context

The editor introduced in ADR 0023 was intentionally small: a textarea, a
Markdown toolbar, Write/Preview tabs, a character count and a Ctrl/Cmd+Enter
shortcut. It works, and it works without JavaScript. Two daily tasks were still
awkward:

- **Reading the source.** Wikitext and Markdown structure is invisible while
  writing. A writer scans for headings, links, templates, tags and code fences
  by eye.
- **Finding and replacing.** The browser's own find does not understand a
  textarea selection, and there is no in-editor replace. Inserting a template
  means typing `{{Template}}` by hand.
- **Looking at an image.** A rendered thumbnail cannot be enlarged. The file
  page and the download are reached only through links elsewhere in the
  interface.

MediaWiki sites solve the last problem with the MultimediaViewer extension. The
project's constraints are unchanged from ADR 0023: no frontend framework, no
Node build step, no CDN, no runtime dependency, and every feature must degrade
to the working server-rendered page. The editor form must still post when
JavaScript is disabled, and the parser remains the only trusted HTML boundary.

## Decision

1. **A synchronized syntax overlay.** The editor surface contains a
   `<pre class="editor-highlight" aria-hidden="true">` behind the textarea.
   JavaScript copies the textarea's `clientWidth`/`clientHeight`, padding,
   font metrics and scroll offsets onto the overlay. The textarea becomes
   transparent only after the client adds `.has-highlight` to the surface, so
   the no-JavaScript form is unchanged. The tokenizer is a small regular
   expression pass over both Markdown and wikitext headings, lists, links,
   `{{templates}}`, tags, bold/italic, inline code, fenced code blocks and
   comments. Unmatched text is HTML-escaped before it enters the overlay.

2. **Find/replace and template insertion.** A toolbar button and Ctrl/Cmd+F
   open a panel with next, previous, replace and replace all. Matches are
   case-insensitive and keep original string offsets. Range edits use
   `document.execCommand("insertText")` first, which preserves the browser's
   native undo stack, and fall back to `setRangeText`. The toolbar also gets a
   `{{T}}` command that wraps the selection in `{{` and `}}`.

3. **A shared media lightbox.** `base.html` includes
   `webui/_media_viewer.html`, a native `<dialog>` that is inert and closed
   without JavaScript. `image_render_maps()` in
   `apps/file/services/files.py` returns the existing name→inline-URL renderer
   map plus a new inline-URL→metadata map carrying the primary file name, the
   file description-page URL and the download URL. Page, file and revision
   views embed it with `json_script`; the editor preview returns it in its JSON
   response. The client adds a small "view" button to each content image. A
   plain image also opens the viewer on click/Enter/Space; an image inside a
   link keeps the link as its primary action and gets the button beside the
   anchor, never nested inside it. The dialog shows the image, caption or alt
   text, file-page link and download link where available. Escape, the close
   button and a backdrop click close it, and focus returns to the trigger.

4. **Accessibility by construction.** The dialog uses `showModal()` for the
   focus trap and focus restoration, with a manual Tab cycle for browsers
   without it. The close button has an accessible name, the image receives the
   caption as its alt text, and the view affordance is keyboard reachable and
   visible on hover, focus or a coarse pointer. Trigger labels come from
   localized `{% ui %}` strings in the shared partial.

5. **No new dependency or build step.** The implementation is vanilla
   JavaScript and one layered CSS file. It adds no CDN request, package,
   bundler or service, and the server renderer's output is unchanged.

## Consequences

- The editing surface gains immediate structural feedback and in-editor
  search/replace while remaining a plain form without JavaScript.
- The overlay is a visual approximation. Its wrapping depends on the textarea's
  computed font and box; the client measures the textarea and re-syncs on
  resize, scroll and font load. It is not a parsing or highlighting authority.
- Syntax highlighting is **not a security boundary**. The overlay escapes all
  source text before building spans, but untrusted content is still rendered
  safely by the server (`apps/parser/render.py`) and never executed by the
  client. A future syntax change must keep the escaping rule.
- The media map is generated from the same resolution pass as the inline image
  map, so embedded images and their viewer links cannot disagree about which
  file a title names.
- New interface strings (`Find`, `Replace`, `Close`, `File page`, `View
  image`, and related labels) must be added to the extracted message registry
  and the Chinese catalogue by the coordinator's extraction step.
- External Markdown images do not have a file page or download URL and get a
  basic lightbox without those links.

## Rejected alternatives

- **Add Prism, highlight.js or CodeMirror.** Each is a dependency, a bundle or
  a build step; CodeMirror would replace the textarea and the no-JavaScript
  path the project deliberately keeps.
- **Highlight in the server-rendered preview only.** That requires a network
  round trip per keystroke or a second rendering surface, and does not help
  while typing.
- **Rewrite the textarea as a contenteditable editor.** It loses native undo,
  selection, form posting and accessibility semantics for a feature that does
  not need them.
- **Use the browser's find.** It cannot replace, cannot report match counts
  inside a textarea, and is outside the editor's keyboard model.
- **Embed the file page and download URLs in the parser output.** That would
  change the versioned render contract and its Rust twin for presentation
  metadata. A keyed side map keeps the renderer output unchanged.

## Follow-up

- Localize and extract the new interface strings in the coordinator step.
- If the renderer eventually gains a structured image token, the side map can
  be folded into it under a new contract version.
