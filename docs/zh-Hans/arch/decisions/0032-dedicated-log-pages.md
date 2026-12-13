# 0032 — 专用操作日志页面

- 状态：已接受
- 日期：2026-12-13
- 规格：`docs/superpowers/plans/2026-12-13-followups.md`（Workstream G）

## 背景

wiki 已经在仅追加的 `special.OperationLog` 中记录每一次写操作，并以三种方式暴露它：
`/special/log/` 的统一列表、`/api/v1/operations/` 的只读 REST 历史，以及 MediaWiki
兼容的 `list=logevents` 模块。保护日志在 `/special/protection-log/` 拥有自己的列表。

MediaWiki 还提供 `Special:Log/<type>` 页面，用于聚焦一种日志类型。功能调研仍把删除、
封禁、权限、上传、移动和巡查列为缺口：调用者可以按事件名过滤统一日志，但没有稳定的
按类型 URL，没有类型特定的格式（过期、组变化、大小），也没有从事件行导航到其日志。

现有约束继续有效：写入走服务，读取视图不得泄露已删除或已隐藏材料，列表是声明式的
并以 50 条分页，每个面向用户的字符串都可翻译。

## 决定

1. **每种 MediaWiki 日志类型一个路由。** `/special/log/<log_type>/`
   （`wiki-special-log`）提供 `delete`、`block`、`rights`、`upload`、`move` 和
   `patrol`。未知类型返回 404。统一的 `/special/log/` 列表保留其现有 slug、筛选和
   输出。保护被有意排除，因为 `/special/protection-log/` 已经拥有该历史；保护 tab
   会重复保护列表更丰富的旧/新/级联模型。
2. **复用声明式列表框架。** `apps.special.services.catalog.logs` 为每种类型定义一个
   `Listing`，并由 `get_log_listing()` 选择。通用 `Listings` 契约增加可选的
   `decorate(request, objects)` 批量钩子。Web 视图是薄分发器；通用列表路由和日志
   路由共享 `_render_listing()`，它负责读取检查、`required_action` 检查、参数校验、
   50 行分页和可选的日志 tab 条。
3. **事件映射与读模型放在一起。** `LOG_TYPE_EVENTS` 把每种类型映射到其操作事件
   （包含 `user.rights_changed` 和 `page.patrolled`，尽管 `list=logevents` 尚未暴露
   它们），`EVENT_LOG_TYPES` 驱动统一日志的事件链接。映射由列表和 Web 视图共享，
   而不是复制进模板。
4. **列与格式。** 每个页面显示时间戳、动作、目标、执行者、原因和类型特定详情：封禁
   过期与标志、权限的新增/移除组、上传的字节大小和文件修订、移动的旧 → 新标题，以及
   巡查状态与修订。目标链接到页面、文件、修订或贡献视图；执行者是账户时链接到贡献。
   页面命名空间通过 decorate 钩子每页解析一次，因此渲染保持恒定查询数。
5. **可见性。**
   - 所有日志页面先运行 `visible_operation_history`，因此删除/恢复行会对没有
     `core.delete_page` 或 `core.suppress_page` 的调用者隐藏。
   - `visible_log_history` 还会对没有已删除内容权限的调用者隐藏已删除的页面、修订和
     文件目标，并对没有 `core.suppress_page` 的调用者隐藏已隐藏的页面或修订目标。
     巡查行指向修订，因此已隐藏修订永远不会通过巡查日志泄露。以 IP 或网段为目标的
     封禁行在没有 `user.block_user` 时隐藏，与 REST 历史一致。
   - 封禁日志页面通过 `required_action` 要求 `user.block_user`。MediaWiki 的封禁日志
     通常是公开的，但本 wiki 已经限制生效封禁列表，并在 REST 操作历史中遮蔽 IP 封禁
     目标。复用这一既有规则可让 IP 形状的封禁数据留在封禁权限之后，是更安全默认值。
   - 权限、上传、移动和巡查页面只要求 `core.read`；隐藏过滤仍逐行应用。
6. **筛选与导航。** 每个页面接受 `target`（部分标题匹配）、`performer`（账户名）和
   `days`（1–3650，留空表示全部时间）。tab 条链接统一日志和每个专用页面；统一日志的
   事件单元格链接到匹配的专用页面；封禁和用户权限界面、上传表单与移动表单链接到各自
   的日志；特殊页面索引增加 Logs 分区。新字符串使用 `gettext`/`{% ui %}`，并随附
   简体中文翻译。

## 后果

- 运维者获得稳定的 `Special:Log/<type>` URL，而无需第二条查询路径：每个页面都通过
  同一个选择器读取相同的 `OperationLog` 行。
- 删除日志是唯一可能对具有读取权限的调用者完全隐藏所有行的页面。这是有意的，与统一
  日志和 REST 历史一致，而不是返回 403。
- `list=logevents` 保持不变，仍支持自己的类型映射；引入新事件时，两个映射必须保持
  同步。权限与巡查有意暂时只在 Web 页面中暴露。
- 新的 `decorate` 钩子是通用的，但目前只有日志使用。其他列表可以在某个单元格需要
  关联数据而又不想产生 N+1 查询时采用它。
- 不需要迁移：这些页面是现有操作日志上的只读投影。
