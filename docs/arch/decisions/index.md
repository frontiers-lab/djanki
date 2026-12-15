# Architecture Decision Records

This index lists the architecture decisions that shape Djanki's core model and API.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](0001-unified-revision-model.md) | Unified revision model with content slots | Accepted |
| [0002](0002-global-revid-and-page-revision-number.md) | Global revid and per-page revision number | Accepted |
| [0003](0003-titles-as-properties-and-bindings.md) | Titles as properties and title bindings | Accepted |
| [0004](0004-title-normalization-and-conflicts.md) | Title normalization, URLs and conflicts | Accepted |
| [0005](0005-permission-ownership-and-object-checks.md) | Permission ownership and object-level checks | Accepted |
| [0006](0006-drf-api-and-versioning.md) | DRF API, versioning and optimistic concurrency | Accepted |
| [0007](0007-content-storage-and-migration-reset.md) | Content storage and migration reset | Accepted |
| [0008](0008-block-model.md) | Block model with history and expiry | Accepted |
| [0009](0009-structured-protection.md) | Structured page protection and protection log | Accepted |
| [0010](0010-category-binding-projection.md) | Category binding projection | Accepted |
| [0011](0011-projection-registry-and-parser-boundary.md) | Projection registry and parser boundary | Accepted |
| [0012](0012-ip-and-range-blocks.md) | IP and range blocks | Accepted |
| [0013](0013-paragraph-locks-and-merge-proposals.md) | Paragraph locks and merge proposals | Accepted |
| [0014](0014-replaceable-components-and-language-neutrality.md) | Replaceable components and language neutrality | Accepted |

Each ADR follows the same structure: status, context, decision, consequences, rejected alternatives and follow-up work.

- [0015: Markdown as the native content language](0015-markdown-native-content-language.md)
- [0016: Link-graph projections and special pages](0016-link-graph-projections.md)
- [0017: History API navigation over server-rendered pages](0017-history-api-navigation.md)
- [0018: User preferences, grant history and revision patrol](0018-user-preferences-grants-and-patrol.md)
- [0019: Interface messages in the MediaWiki namespace](0019-mediawiki-namespace-interface-messages.md)
- [0020: Typed hook contracts and a plugin host](0020-typed-hooks-and-plugin-host.md)
- [0021: File description pages](0021-file-description-pages.md)
- [0022: Separate browser editors for content and properties](0022-browser-content-and-property-editing.md)
- [0023: Interface redesign around wiki conventions](0023-interface-redesign.md)
- [0024: Session and credential lifecycle](0024-session-and-credential-lifecycle.md)
- [0025: Template modules and category sort keys](0025-template-modules-and-category-sort-keys.md)
- [0026: Revision change tags](0026-change-tags.md)
- [0027: Scribunto libraries and tracking categories](0027-scribunto-libraries-and-tracking-categories.md)
- [0028: Bot passwords, protection log and expiry notifications](0028-bot-passwords-protection-log-and-notifications.md)
- [0029: Block parity flags, talk-page exception and hidden users](0029-block-parity.md)
- [0030: Typed hook completion and plugin-host hardening](0030-typed-hook-completion.md)
- [0031: Rollback](0031-rollback.md)
- [0032: Dedicated operation-log pages](0032-dedicated-log-pages.md)
- [0033: Chinese variant conversion](0033-chinese-variant-conversion.md)
- [0034: Tag administration](0034-tag-administration.md)
- [0035: Partial blocks](0035-partial-blocks.md)
- [0036: Watchlist change notifications](0036-watchlist-notifications.md)
- [0037: Recent-changes log rows](0037-recent-changes-log-rows.md)
- [0038: Browser moderation actions](0038-browser-moderation-actions.md)
- [0039: Cite footnotes and SyntaxHighlight rendering](0039-cite-and-syntaxhighlight.md)
- [0040: CAPTCHA (ConfirmEdit equivalent)](0040-captcha-confirmedit.md)
- [0041: Title, username and spam blacklists](0041-title-and-spam-blacklists.md)
- [0042: Account renaming](0042-user-rename.md)
- [0043: Nuke mass deletion](0043-nuke-mass-deletion.md)
- [0044: Search namespace filtering and suggestions](0044-search-namespace-and-suggestions.md)
- [0045: Action API protocol compatibility](0045-action-api-protocol-compatibility.md)
- [0046: Watchlist raw editing and expiry](0046-watchlist-raw-edit-and-expiry.md)
- [0047: Editor and media viewer](0047-editor-and-media-viewer.md)
- [0048: Interwiki map](0048-interwiki-map.md)
- [0049: Grouped recent changes and live updates](0049-grouped-recent-changes-and-live-updates.md)
- [0050: Search highlighting and opensearch](0050-search-highlighting-and-opensearch.md)
- [0051: File version history and management UI](0051-file-history-and-management-ui.md)
- [0052: TemplateData](0052-templatedata.md)
- [0053: PageImages and CiteThisPage](0053-pageimages-and-citethispage.md)
- [0054: XML import and export](0054-xml-import-export.md)
- [0055: Djanki interface-message namespace](0055-djanki-interface-namespace.md)
- [0056: Parser depth](0056-parser-depth.md)
- [0057: Special listing pages](0057-special-listing-pages.md)
- [0058: Special tool pages](0058-special-tool-pages.md)
- [0059: Action API completion](0059-action-api-completion.md)
- [0060: Background job queue](0060-background-job-queue.md)
- [0061: Rate limits](0061-rate-limits.md)
- [0062: Abuse filter](0062-abuse-filter.md)
- [0063: CheckUser](0063-checkuser.md)
- [0064: TOTP two-factor authentication](0064-totp-two-factor.md)
- [0065: Notifications and Thanks](0065-notifications-and-thanks.md)
- [0066: ReplaceText](0066-replace-text.md)
- [0067: Recent-changes filters and bookmarks](0067-recent-changes-filters-and-bookmarks.md)
- [0068: Watchlist finishing](0068-watchlist-finishing.md)
- [0069: Media pipeline](0069-media-pipeline.md)
- [0071: Permission errors and subsequent-IP autoblocks](0071-permission-errors-and-subsequent-ip-autoblocks.md)
- [0072: RTL layout](0072-rtl-layout.md)
- [0073: Template insertion and suggestion recall](0073-template-insertion-and-suggestion-recall.md)
- [0076: Editable sidebar](0076-editable-sidebar.md)
- [0070: Watcher counts, history sizes and contribution filters](0070-watcher-counts-history-sizes-and-contribution-filters.md)
- [0074: CodeEditor content models](0074-codeeditor-content-models.md)
- [0075: Gadgets](0075-gadgets.md)
- [0077: Frontend coherence pass](0077-frontend-coherence-pass.md)
- [0078: Native governance UI instead of Django admin](0078-native-governance-ui.md)
