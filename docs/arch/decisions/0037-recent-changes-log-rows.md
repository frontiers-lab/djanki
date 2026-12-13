# 0037 — Recent changes interleaves operation-log rows

- Status: Accepted
- Date: 2026-12-13
- Spec: Workstream RC (recent-changes log-row interleaving)

## Context

Djanki already records every write operation in the append-only
`special.OperationLog` and exposes it through `/special/log/`,
`/special/log/<type>/`, `/api/v1/operations/` and MediaWiki
`list=logevents`. The browser `/recent-changes/` page and MediaWiki
`list=recentchanges` only listed `core.Revision` rows, so blocks, deletions,
moves, uploads, rights changes and patrol actions were invisible in the stream a
reader actually watches.

The feature survey (`docs/arch/mw-feature-survey.md` §3) marks both `hidelog`
and interleaved log rows as gaps. MediaWiki's `Special:RecentChanges` mixes edit
and log rows in one time-ordered list, and its API exposes `rctype`, `rclogtype`
and log-specific fields on `list=recentchanges`.

The constraints stay in force: reads must never reveal deleted or suppressed
material without the matching right, the dedicated logs remain the authority on
what each operation exposes, block data stays behind `user.block_user`, and the
browser stays server-rendered.

## Decision

1. **One shared row model.** `apps.special.services.recent_changes` defines a
   frozen `RecentChangeRow` with `kind` (`revision`/`log`), `timestamp`,
   `namespace`/`title`/`page_id`, `actor_name`, `comment`, the revision flags
   (`revision_id`, `parent_revision_id`, `minor`, `bot`, `patrolled`, `is_new`,
   `byte_change`, `tags`, `is_current`, `watched`) and the log fields (`log_id`,
   `event`, `log_type`, `log_action`, `target_type`, `target_id`,
   `target_title`, `details`). `sort_key` is
   `(timestamp, kind_rank, id)`; sorting it in reverse puts revisions before log
   rows on an exact timestamp tie, so both surfaces order identically.
   `RecentChangesFilters` carries the shared filter set: time bound, namespaces,
   performer, required/shown/hidden change tags, the hide flags, `hide_log` and
   `log_type`.
2. **Source selectors.**
   - `revision_rows()` reads `visible_pages()`-scoped revisions, always hides
     `Revision.deleted`, hides suppressed revisions unless the caller holds
     `core.suppress_page`, and applies the existing namespace/user/tag/minor/
     bot/anonymous/logged-in/self/patrolled filters. Byte deltas and watch
     annotations are opt-in so the MediaWiki adapter keeps a lighter query.
   - `log_rows()` reads `visible_log_operations()` (the generalized form of
     `visible_log_history()`), so delete/restore events require the
     deleted-content right, suppressed and deleted targets follow the dedicated
     log rules, and IP/range blocks require `user.block_user`. Recent changes
     additionally hide every block row without `user.block_user` because the
     block log page itself requires that right. A hidden block target is always
     rendered `(hidden)` and the operation-log row stores no username or target
     id for it, so no caller can recover it from recent changes.
   - Log target namespaces are resolved for the whole page in two batched
     queries (page targets and revision targets); user targets use the `User`
     namespace, file targets use `File`, and IP/range targets stay in main.
3. **Bounded merge.** `merge_recent_changes(user, filters, limit, page)` reads at
   most `limit * page` rows from each included source, merges them by
   `sort_key`, and slices the requested page. This is exact: a row outside the
   first `limit * page` of its own source cannot be inside the first
   `limit * page` of the union, because every row above it in that source would
   rank above it in the union. Two `COUNT` queries supply the pager total. The
   result object mirrors Django's `Page` surface (`number`, `has_next`,
   `paginator.num_pages`), so the shared pager partial is unchanged.
4. **Browser `/recent-changes/`.** Log rows are included by default. New
   `hidelog=1` and `logtype=<type>` filters join the existing revision filters;
   unknown `logtype` values are ignored. Rows show a log-type chip linking the
   dedicated log page, the action label, any operation-detail summary and a
   target link for page, file, revision or user targets. Revision rows keep
   their diff/history, byte delta, patrol and rollback actions. The RSS feed
   reuses the same merge with anonymous visibility.
5. **MediaWiki `list=recentchanges`.** `rctype=all|revision|log` defaults to
   `all`; `revision` reproduces the previous edit-only feed and `log` returns
   only log rows. `rclogtype` narrows log rows and an unknown value is a `400`.
   `rcshow`/`rchide` accept `hidelog` (and `log`) in addition to the standard
   flags and change-tag names. Revision rows keep `type=edit` and their old
   fields; log rows emit `type=log`, `logid`, `logtype`, `logaction`, `details`,
   `revid: null`, and `pageid` when the target is a page or revision. Filters
   apply to both sources where meaningful; revision-only flags (`minor`, `bot`,
   `patrolled`) cannot match log rows. Continuation stays offset-based: the
   adapter reads `offset + limit + 1` rows from each source, merges and slices,
   so `rccontinue` remains deterministic.
6. **Tag semantics.** Change-tag filters describe revision applications. The
   operation log stores a tag-name snapshot in `details["tags"]` instead of a
   relational application row, and SQLite rejects JSON array containment, so a
   tag filter returns revision rows only and omits log rows. Log rows still emit
   their snapshot tags as chips.

## Consequences

- The web page and the MediaWiki module share ordering, filters and visibility;
  a future filter only needs to be added to `RecentChangesFilters` and both
  surfaces.
- Query cost is constant per page: two counts, one revision query with the
  title-binding and tag prefetches, one log query, two batched target lookups
  and the permission checks. A mixed-page query-budget test pins this.
- `rctype=revision` keeps client compatibility, while the default becomes richer
  than before. Clients that cannot handle log rows must pass `rctype=revision`
  or `rchide=hidelog`.
- Tag-filtered feeds intentionally show no log rows. Filtering operation details
  would need a relational tag projection on the operation log, which is out of
  scope here.
- No migration is required: the feature is a read projection over the existing
  revision and operation-log tables.
