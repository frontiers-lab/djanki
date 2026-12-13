# 0037 — 最近更改混排操作日志行

- 状态：已接受
- 日期：2026-12-13
- 规格：Workstream RC（recent-changes log-row interleaving）

## 背景

Djanki 已在仅追加的 `special.OperationLog` 中记录每个写操作，并通过
`/special/log/`、`/special/log/<type>/`、`/api/v1/operations/` 和 MediaWiki
`list=logevents` 暴露它。浏览器 `/recent-changes/` 页面和 MediaWiki
`list=recentchanges` 此前只列出 `core.Revision` 行，因此封禁、删除、移动、上传、
权限变更和巡查动作在读者实际关注的流中不可见。

功能调研（`docs/arch/mw-feature-survey.md` §3）把 `hidelog` 和混排日志行都标为
缺口。MediaWiki 的 `Special:RecentChanges` 在同一个按时间排序的列表中混合编辑行与
日志行，其 API 在 `list=recentchanges` 上暴露 `rctype`、`rclogtype` 以及日志专用
字段。

约束仍然有效：读取绝不能在缺少相应权限时泄露已删除或已隐藏材料，专用日志仍是每个
操作暴露内容的权威，封禁数据仍在 `user.block_user` 之后，浏览器保持服务端渲染。

## 决定

1. **单一共享行模型。** `apps.special.services.recent_changes` 定义冻结的
   `RecentChangeRow`，含 `kind`（`revision`/`log`）、`timestamp`、
   `namespace`/`title`/`page_id`、`actor_name`、`comment`，修订标志
   （`revision_id`、`parent_revision_id`、`minor`、`bot`、`patrolled`、`is_new`、
   `byte_change`、`tags`、`is_current`、`watched`）以及日志字段（`log_id`、
   `event`、`log_type`、`log_action`、`target_type`、`target_id`、
   `target_title`、`details`）。`sort_key` 是
   `(timestamp, kind_rank, id)`；按它反向排序会在完全相同的时间戳并列时让修订排在
   日志行之前，因此两个界面顺序一致。`RecentChangesFilters` 携带共享筛选集：时间
   边界、命名空间、执行者、必需/显示/隐藏的变更标签、隐藏标志、`hide_log` 和
   `log_type`。
2. **来源选择器。**
   - `revision_rows()` 读取 `visible_pages()` 范围内的修订，始终隐藏
     `Revision.deleted`，除非调用者持有 `core.suppress_page` 否则隐藏已隐藏修订，
     并应用既有的命名空间/用户/标签/小编辑/机器人/匿名/已登录/自己/已巡查筛选。
     字节差值和监视标注需显式选择，以便 MediaWiki 适配器保持较轻的查询。
   - `log_rows()` 读取 `visible_log_operations()`（`visible_log_history()` 的泛化
     形式），因此删除/恢复事件需要已删除内容权限，已隐藏和已删除目标遵循专用日志
     规则，IP/网段封禁需要 `user.block_user`。最近更改还额外对没有
     `user.block_user` 的调用者隐藏所有封禁行，因为封禁日志页面本身需要该权限。
     隐藏的封禁目标始终渲染为 `(hidden)`，且操作日志行不为其存储用户名或目标 id，
     因此任何调用者都无法从最近更改中恢复它。
   - 日志目标命名空间在整个页面上通过两次批量查询解析（页面目标和修订目标）；用户
     目标使用 `User` 命名空间，文件目标使用 `File`，IP/网段目标留在主命名空间。
3. **有界合并。** `merge_recent_changes(user, filters, limit, page)` 从每个纳入
   来源读取至多 `limit * page` 行，按 `sort_key` 合并，并切出请求页。这是精确的：
   源中位于其自身前 `limit * page` 之外的行，不可能落在并集的前 `limit * page` 内，
   因为该源中排在它上面的每一行在并集中也会排在它上面。两次 `COUNT` 查询提供
   分页器总数。结果对象镜像 Django 的 `Page` 接口（`number`、`has_next`、
   `paginator.num_pages`），因此共享分页局部模板不变。
4. **浏览器 `/recent-changes/`。** 默认包含日志行。新的 `hidelog=1` 和
   `logtype=<type>` 筛选加入既有修订筛选；未知 `logtype` 值被忽略。行显示链接到
   专用日志页面的日志类型 chip、动作标签、任何操作详情摘要，以及针对页面、文件、
   修订或用户目标的目标链接。修订行保留其差异/历史、字节变化、巡查和回退动作。
   RSS feed 复用同一合并，并使用匿名可见性。
5. **MediaWiki `list=recentchanges`。** `rctype=all|revision|log` 默认为 `all`；
   `revision` 复现此前仅编辑的 feed，`log` 只返回日志行。`rclogtype` 收窄日志行，
   未知值是 `400`。`rcshow`/`rchide` 除标准标志和变更标签名外接受 `hidelog`
   （以及 `log`）。修订行保留 `type=edit` 及其旧字段；日志行发出 `type=log`、
   `logid`、`logtype`、`logaction`、`details`、`revid: null`，当目标是页面或修订时
   还发出 `pageid`。筛选在有意义处应用于两个来源；仅修订标志（`minor`、`bot`、
   `patrolled`）无法匹配日志行。续页仍基于偏移量：适配器从每个来源读取
   `offset + limit + 1` 行，合并并切片，因此 `rccontinue` 保持确定性。
6. **标签语义。** 变更标签筛选描述修订应用。操作日志在 `details["tags"]` 中存储
   标签名快照，而不是关系型应用行，且 SQLite 拒绝 JSON 数组包含，因此标签筛选只
   返回修订行并省略日志行。日志行仍将其快照标签作为 chip 发出。

## 后果

- Web 页面和 MediaWiki 模块共享排序、筛选和可见性；未来筛选只需加入
  `RecentChangesFilters` 和两个界面。
- 每页查询成本恒定：两次计数、一次带标题绑定和标签预取的修订查询、一次日志查询、
  两次批量目标查找以及权限检查。混合页面查询预算测试固定这一点。
- `rctype=revision` 保持客户端兼容，而默认值比之前更丰富。无法处理日志行的客户端
  必须传入 `rctype=revision` 或 `rchide=hidelog`。
- 按标签筛选的 feed 有意不显示日志行。筛选操作详情需要在操作日志上建立关系型标签
  投影，这不在本 ADR 范围内。
- 无需迁移：该功能是对既有修订和操作日志表的读取投影。
